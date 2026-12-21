"""Telegram commands. Authorization comes from current bindings, never callback_data."""

import re
from datetime import UTC, datetime

from sqlalchemy import select

from sentinel.core.config import get_settings
from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.notifications import NotificationLog as Job
from sentinel.db.models.notifications import NotificationTarget as Target
from sentinel.db.models.person import Alert
from sentinel.db.models.tenant import Tenant
from sentinel.services.analytics.incidents import review
from sentinel.services.notifications import reports
from sentinel.services.notifications.cards import ACTIONS, STATUS
from sentinel.services.notifications.client import TelegramAPI
from sentinel.services.notifications.links import link, unlink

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
    "/status — состояние камер\n/alerts — открытые замечания\n"
    "/history — история за неделю\n/summary — сводка дня\n"
    "/unlink — отключить этот чат от всех салонов\n\n"
    "Для одного эпизода бот обновляет одну карточку до завершения проверки.\n"
    "В группе управлять замечаниями могут её администраторы."
)


async def _report(chat_id: str, cmd: str) -> list[str]:
    async with AsyncSessionLocal() as db:
        targets = (await db.scalars(select(Target).where(Target.chat_id == chat_id))).all()
        sections = []
        if not targets:
            return []
        now = datetime.now(UTC)
        if any(t.tenant_id is None and t.role == "owner" for t in targets):
            sections.append(await reports.ranking(db, now))
        scopes = {t.tenant_id for t in targets if t.tenant_id and (cmd == "/status" or t.role != "support")}
        global_support = any(t.tenant_id is None and t.role == "support" for t in targets)
        stmt = select(Tenant).where(Tenant.is_active.is_(True))
        if not (global_support and cmd == "/status"):
            stmt = stmt.where(Tenant.id.in_(scopes))
        for tenant in await db.scalars(stmt.order_by(Tenant.name).limit(12)):
            if cmd == "/status":
                sections.append(reports.camera_status(tenant))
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
    if cmd not in COMMANDS.values() and cmd != "/start":
        if chat.get("type") != "private":
            return
        cmd = "/help"
    chat_id = str(chat["id"])

    async def send(body: str, markup: dict = KEYBOARD) -> None:
        await api.call("sendMessage", chat_id=chat_id, text=body, parse_mode="HTML",
                       reply_markup=markup, protect_content=True)

    if not await api.may_manage(chat, msg.get("from") or {}):
        await send("Команда доступна администратору чата. Проверьте права бота.", REMOVE)
        return
    if cmd == "/start" and len(parts) == 2:
        async with AsyncSessionLocal.begin() as db:
            result = await link(db, parts[1], chat)
        if result:
            await send(result)
        else:
            await send("Приглашение недействительно или истекло.\n\n" + WELCOME, REMOVE)
    elif cmd == "/unlink":
        async with AsyncSessionLocal.begin() as db:
            await unlink(db, chat_id)
        await send("Уведомления в этом чате отключены.", REMOVE)
    elif cmd in ("/start", "/help"):
        async with AsyncSessionLocal() as db:
            linked = await db.scalar(select(Target.id).where(Target.chat_id == chat_id).limit(1))
        frontend = get_settings().FRONTEND_URL.rstrip("/")
        if chat.get("type") == "private" and frontend.startswith("https://") and (
            not linked or cmd == "/help"
        ):
            intro = HELP if linked else "🛡 <b>Sentinel · Вай Тай</b>"
            await send(f"{intro}\n\n{KEY_LOGIN}", {"inline_keyboard": [[{
                "text": "Войти по личному ключу", "url": frontend + "/?key",
            }]]})
        else:
            await send(HELP if linked else WELCOME, KEYBOARD if linked else REMOVE)
    else:
        sections = await _report(chat_id, cmd)
        if not sections:
            await send(WELCOME, REMOVE)
        for text in sections:
            await send(text)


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
