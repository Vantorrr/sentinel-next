"""Telegram commands. Authorization comes from current bindings, never callback_data."""

import asyncio
import re
from datetime import UTC, datetime

from loguru import logger
from sqlalchemy import select

from sentinel.core.config import get_settings
from sentinel.core.events import EventBus
from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.notifications import NotificationLog as Job
from sentinel.db.models.notifications import NotificationTarget as Target
from sentinel.db.models.person import Alert
from sentinel.db.models.tenant import Tenant
from sentinel.services.analytics.incidents import review
from sentinel.services.notifications import reports
from sentinel.services.notifications.cards import ACTIONS, STATUS, safe
from sentinel.services.notifications.client import TelegramAPI
from sentinel.services.notifications.links import authorized_targets, link, unlink

COMMANDS = {
    "📊 Статус": "/status",
    "🔔 Замечания": "/alerts",
    "📋 История": "/history",
    "🗒 Сводка": "/summary",
    "ℹ️ Помощь": "/help",
    "🔓 Отвязать": "/unlink",
}
KEYBOARD = {
    "keyboard": [[{"text": key} for key in list(COMMANDS)[i:i + 2]] for i in range(0, 6, 2)],
    "resize_keyboard": True,
    "is_persistent": True,
}
BOOK_BUTTON = "📕 Красная книга"
BOOK_KEYBOARD = {
    **KEYBOARD,
    "keyboard": [*KEYBOARD["keyboard"], [{"text": BOOK_BUTTON}]],
}
BOOK_HELP = (
    "📕 <b>Поиск по Красной книге</b>\n"
    "Напишите /book и один вопрос о правиле. Пример команды\n"
    "<code>/book Можно ли администратору сидеть?</code>\n"
    "До 20 вопросов за сутки. Не указывайте данные гостей."
)
BOOK_UNAVAILABLE = "Поиск по Красной книге сейчас недоступен. Попробуйте позже."
REMOVE = {"remove_keyboard": True}
KEY_LOGIN = (
    "Введите личный ключ в кабинете и нажмите «Подключить Telegram». "
    "Не отправляйте постоянный ключ в переписку."
)
WELCOME = (
    "🛡 <b>Sentinel · Вай Тай</b>\n\n"
    "Получите одноразовую ссылку в кабинете в разделе «Уведомления» и откройте её в Telegram. "
    "Не отправляйте API-ключ в чат."
)
HELP = (
    "📕 <b>Sentinel · Вай Тай</b>\n"
    "/status — камеры и итоги дня\n/alerts — открытые замечания и эпизоды на проверке\n"
    "/history — история за неделю\n/summary — сводка дня\n"
    "/unlink — отключить этот чат от всех салонов\n\n"
    "Для одного эпизода бот обновляет одну карточку до завершения проверки.\n"
    "В группе управлять замечаниями могут её администраторы."
)


async def _book_scope(chat_id: str) -> str | None:
    """Authorize each lookup from current bindings, never from chat input."""
    async with AsyncSessionLocal() as db:
        tenants = list(await db.scalars(
            authorized_targets().with_only_columns(Target.tenant_id)
            .join(Tenant, Tenant.id == Target.tenant_id)
            .where(
                Target.chat_id == chat_id, Tenant.is_active.is_(True),
                Target.role.in_(("admin", "manager", "owner")),
            ).order_by(Target.id)
        ))
    if tenants:
        from sentinel.services.llm.book import status

        # A newly installed edition is loaded from disk on the first status call.
        def find_installed() -> str | None:
            return next((tid for tid in dict.fromkeys(tenants) if status(tid)["available"]), None)

        return await asyncio.to_thread(find_installed)
    return None


async def _book_limit(chat_id: str) -> str | None:
    """Per chat, shared across salons, workers and restarts. Never cache the question."""
    redis = EventBus.get()._pub
    if redis is None:
        return BOOK_UNAVAILABLE
    key = f"tg:book:{chat_id}"
    if not await redis.set(key + ":pause", 1, nx=True, ex=8):
        return "Между вопросами нужно подождать 8 секунд."
    async with redis.pipeline() as pipe:
        count, _ = await pipe.incr(key).expire(key, 86400, nx=True).execute()
    if count > 20:
        return "Достигнут лимит в 20 вопросов за 24 часа. Попробуйте позже."
    return None


async def _book_answer(tenant_id: str, chat_id: str, question: str) -> str:
    question = " ".join(question.split())
    if not question:
        return BOOK_HELP
    if not 4 <= len(question) <= 240 or re.search(
        r"(?i)https?://|www\.|[<>\x00-\x1f]|\b(?:pdf|dump|export|целиком|дословно)\b"
        r"|\b(?:скача|выгруз|экспортир|перепиш|скопир|процитир|игнориру)\w*"
        r"|\b(?:всю|все|весь)\s+(?:книг|текст|страниц|глав|документ)\w*"
        r"|\b(?:книг|текст|глав|документ)\w*\s+полностью\b"
        r"|\b(?:стр|страниц\w*|с)[\W_]*\d"
        r"|\b(?:глав[аеуы]|гл)[\W_]+\d+[\W_]*$", question,
    ):
        return "Задайте вопрос о конкретном правиле (4–240 знаков). Текст книги целиком не выдаётся."
    if limit := await _book_limit(chat_id):
        return limit
    from sentinel.services.llm.book import lookup

    result = await lookup(tenant_id, question)
    if not result or not result.get("book_available"):
        return BOOK_UNAVAILABLE
    pages: dict[int, bool] = {}
    for source in result.get("sources") or ():
        page = source.get("page")
        if type(page) is int and 0 < page <= 9999:
            pages[page] = pages.get(page, False) or bool(source.get("ocr"))
        if len(pages) == 3:
            break
    text = " ".join((result.get("answer") or "").split())
    if not result.get("grounded") or not pages or not text:
        return "В Красной книге не нашлось подтверждения. Уточните вопрос или обратитесь к управляющему."
    answer = safe(text if len(text) <= 550 else text[:549] + "…", 550)
    refs = ", ".join(str(page) for page in pages)
    note = "\nТекст распознан со скана. Сверьте его с оригиналом." if any(pages.values()) else ""
    return f"📕 <b>Красная книга</b>\n{answer}\n\nИсточник · с. {refs}{note}"


async def _report(chat_id: str, cmd: str) -> list[str]:
    async with AsyncSessionLocal() as db:
        targets = (await db.scalars(authorized_targets().where(Target.chat_id == chat_id))).all()
        sections = []
        if not targets:
            return []
        now = datetime.now(UTC)
        if any(t.tenant_id is None and t.role == "owner" for t in targets):
            sections.append(await reports.ranking(db, now))
        service = {t.tenant_id for t in targets if t.tenant_id and t.role in ("admin", "manager", "owner")}
        scopes = service.copy()
        if cmd == "/status":
            scopes.update(t.tenant_id for t in targets if t.tenant_id and t.role == "support")
        global_support = any(t.tenant_id is None and t.role == "support" for t in targets)
        stmt = select(Tenant).where(Tenant.is_active.is_(True))
        if not (global_support and cmd == "/status"):
            stmt = stmt.where(Tenant.id.in_(scopes))
        for tenant in await db.scalars(stmt.order_by(Tenant.name).limit(12)):
            if cmd == "/status":
                if tenant.id in service:
                    target_ids = [t.id for t in targets if t.tenant_id == tenant.id and t.role != "support"]
                    sections.append(await reports.service_status(db, tenant, now, target_ids))
                else:
                    sections.append(reports.camera_status(tenant, now, show_desk=False))
            elif cmd == "/summary":
                sections.append(await reports.digest(db, tenant, now, narrative=True))
            else:
                sections.append(await reports.incidents(db, tenant, cmd == "/history"))
        return sections or ["Для этой роли доступны только технические уведомления."]


async def message(api: TelegramAPI, msg: dict, username: str) -> None:
    chat = msg.get("chat") or {}
    text = (msg.get("text") or "").strip()
    if not text or not chat.get("id"):
        return
    parts = text.split(maxsplit=1)
    cmd, _, mention = COMMANDS.get(text, parts[0]).partition("@")
    if mention and mention.lower() != username.lower():
        return
    if text == BOOK_BUTTON:
        cmd = "/book"
        parts = [cmd]
    private = chat.get("type") == "private"
    if cmd == "/book" and (not private or type(chat["id"]) is not int or chat["id"] <= 0):
        return
    if cmd not in COMMANDS.values() and cmd not in ("/start", "/book"):
        if chat.get("type") != "private":
            return
        cmd = "/help"
    chat_id = str(chat["id"])

    async def send(body: str, markup: dict | None) -> None:
        options = {"reply_markup": markup} if markup else {}
        if cmd in ("/book", "/alerts", "/history"):
            options["link_preview_options"] = {"is_disabled": True}
        await api.call("sendMessage", chat_id=chat_id, text=body, parse_mode="HTML",
                       protect_content=True, **options)

    if not await api.may_manage(chat, msg.get("from") or {}):
        await send("Команда доступна администратору чата. Проверьте права бота.", REMOVE)
        return
    if cmd == "/book":
        scope = None
        try:
            scope = await _book_scope(chat_id)
            if scope:
                body = await _book_answer(scope, chat_id, parts[1] if len(parts) > 1 else "")
            else:
                body = "Поиск доступен в личном чате сотрудника подключённого салона пилотной программы."
        except Exception as exc:
            logger.warning("Telegram book lookup unavailable: {}", type(exc).__name__)
            body = BOOK_UNAVAILABLE
        # A denied request must not remove the recipient's existing alert menu.
        await send(body, BOOK_KEYBOARD if scope else None)
        return

    async def keyboard() -> dict:
        if private:
            try:
                async with asyncio.timeout(1):
                    if await _book_scope(chat_id):
                        return BOOK_KEYBOARD
            except Exception as exc:
                # Optional search must not interrupt incident reports or linking.
                logger.warning("Telegram book menu unavailable: {}", type(exc).__name__)
        return KEYBOARD

    if cmd == "/start" and len(parts) == 2:
        async with AsyncSessionLocal.begin() as db:
            result = await link(db, parts[1], chat)
        if result:
            await send(result, await keyboard())
        else:
            await send("Приглашение недействительно или истекло.\n\n" + WELCOME, REMOVE)
    elif cmd == "/unlink":
        async with AsyncSessionLocal.begin() as db:
            await unlink(db, chat_id)
        await send("Уведомления в этом чате отключены.", REMOVE)
    elif cmd in ("/start", "/help"):
        async with AsyncSessionLocal() as db:
            linked = await db.scalar(select(Target.id).where(Target.chat_id == chat_id).limit(1))
        menu = await keyboard() if linked else REMOVE
        help_text = HELP + ("\n\n" + BOOK_HELP if menu is BOOK_KEYBOARD else "")
        frontend = get_settings().FRONTEND_URL.rstrip("/")
        if chat.get("type") == "private" and frontend.startswith("https://") and (
            not linked or cmd == "/help"
        ):
            intro = help_text if linked else "🛡 <b>Sentinel · Вай Тай</b>"
            await send(f"{intro}\n\n{KEY_LOGIN}", {"inline_keyboard": [[{
                "text": "Войти по личному ключу", "url": frontend + "/?key",
            }]]})
        else:
            await send(help_text if linked else WELCOME, menu)
    else:
        sections = await _report(chat_id, cmd)
        if not sections:
            await send(WELCOME, REMOVE)
            return
        menu = await keyboard()
        for text in sections:
            await send(text, menu)


async def callback(api: TelegramAPI, cb: dict) -> None:
    msg = cb.get("message") or {}
    chat = msg.get("chat") or {}
    actor = cb.get("from") or {}

    async def answer(text: str) -> None:
        await api.call("answerCallbackQuery", callback_query_id=cb["id"], text=text)

    match = re.fullmatch(r"rb:([0-9]{1,10}):(ack|fix|fp)", cb.get("data") or "")
    if not match or not await api.may_manage(chat, actor):
        await answer("Нет прав на изменение замечания")
        return
    alert_id = int(match[1])
    if alert_id > 2147483647:
        await answer("Некорректный номер замечания")
        return
    status = ACTIONS[match[2]]
    async with AsyncSessionLocal.begin() as db:
        # Match the exact delivered card. Even a forged id in an authorized chat
        # must not update a different salon, or an escalation never sent here.
        alert = await db.scalar(
            select(Alert)
            .join(Job, Job.alert_id == Alert.id)
            .join(Target, Target.id == Job.target_id)
            .join(Tenant, Tenant.id == Alert.tenant_id)
            .where(
                Alert.id == alert_id, Job.tenant_id == Alert.tenant_id,
                Job.target_id.in_(authorized_targets().with_only_columns(Target.id).correlate(None)),
                Target.chat_id == str(chat["id"]), Job.message_id == msg.get("message_id"),
                Job.message_id.is_not(None), Tenant.is_active.is_(True),
                Target.role.in_(("admin", "manager", "owner")),
                (Target.tenant_id == Alert.tenant_id) |
                (Target.tenant_id.is_(None) & (Target.role == "owner")),
            ).with_for_update(of=Alert)
        )
        if not alert:
            response = "Нет доступа к этому замечанию"
        else:
            try:
                await review(db, alert, status, f"tg:{actor['id']}")
                response = STATUS[status]
            except ValueError as exc:
                response = str(exc)
    await answer(response)
