"""Transactional routing, per-chat deduplication and retryable Telegram delivery."""

import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from loguru import logger
from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.config import get_settings
from sentinel.core.events import EventBus, EventType
from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.camera import CameraRecord
from sentinel.db.models.notifications import NotificationLog as Job
from sentinel.db.models.notifications import NotificationTarget as Target
from sentinel.db.models.person import Alert
from sentinel.db.models.tenant import Tenant
from sentinel.services.analytics.evidence import read_photo
from sentinel.services.analytics.rules import is_open
from sentinel.services.notifications.cards import (
    LABELS, caption, controls, desk_seconds, elapsed, safe, utc,
)
from sentinel.services.notifications.client import TelegramAPI, TelegramError
from sentinel.services.notifications.links import authorized_targets

cfg = get_settings()
MANAGER_AT = 4 * 60
OWNER_AT = 15 * 60
FRESH = timedelta(seconds=30)
MAX_ATTEMPTS = 7
STALE_CONFIRMATION = "Подтверждение старше 30 с"
CARD_KIND = {"admin": "incident", "manager": "manager", "owner": "owner"}
TEST_COOLDOWN = timedelta(seconds=60)
TEST_BODY = "✅ <b>Sentinel · Проверка доставки</b>\nБот подключён к этому чату. Отвечать не нужно."


def level_due(alert: Alert, now: datetime) -> int | None:
    """Only new, recently observed violations may create or escalate a card."""
    if alert.status != "new" or alert.ended_at or not alert.last_seen_at:
        return None
    age = now - utc(alert.last_seen_at)
    if not -timedelta(seconds=5) <= age <= FRESH:
        return None
    duration = elapsed(alert)
    return 2 if duration >= OWNER_AT else 1 if duration >= MANAGER_AT else 0


async def recipients(db: AsyncSession, tenant_id: str | None, roles: list[str]):
    targets = authorized_targets().where(
        or_(Target.tenant_id == tenant_id, Target.tenant_id.is_(None)),
        Target.role.in_(roles),
    ).order_by(Target.tenant_id.nulls_last(), Target.id)
    return (await db.scalars(targets)).all()


async def queue_incident(db: AsyncSession, alert: Alert) -> None:
    """Run after flushing the alert. No network calls in the incident transaction."""
    if not cfg.TELEGRAM_BOT_TOKEN:
        return
    if alert.severity not in {"critical", "high"} and (
        alert.remark_code or alert.type != EventType.ZONE_VIOLATION
    ):
        return
    now = datetime.now(UTC)
    level = level_due(alert, now)
    # Refresh the original messages instead of repeatedly pinging a chat.
    seconds = desk_seconds(alert)
    bucket = seconds // 60 if seconds is not None else elapsed(alert) // 300
    revision = f"{alert.status}:{bool(alert.ended_at)}:{bucket}:{level}"
    await db.execute(
        update(Job)
        .where(Job.alert_id == alert.id, Job.revision != revision,
               Job.status.in_(("sent", "pending")))
        .values(
            status="pending", revision=revision,
            attempts=case((Job.status == "sent", 0), else_=Job.attempts),
            next_attempt_at=case((Job.status == "sent", now), else_=Job.next_attempt_at),
        )
    )
    if level is None:
        return
    roles = list(CARD_KIND)[:level + 1]
    targets = await recipients(db, alert.tenant_id, roles)
    tenant = await db.get(Tenant, alert.tenant_id)
    seen = utc(alert.last_seen_at)
    can_resume = bool(tenant and seen <= now and is_open(tenant, now) and is_open(tenant, seen))
    previous_level = alert.escalated_level or 0
    for target in targets:
        tier = roles.index(target.role)
        key = f"incident:{alert.id}:{target.chat_id}"
        kind = CARD_KIND[target.role]
        statement = insert(Job).values(
            dedupe_key=key, tenant_id=alert.tenant_id, alert_id=alert.id,
            target_id=target.id, revision=revision, kind=kind,
        )
        # A stale first send reserves this chat's unique key. Only a genuinely
        # newer observation may reuse it, without resetting the retry budget.
        await db.execute(statement.on_conflict_do_update(
            index_elements=["dedupe_key"],
            set_={"status": "pending", "revision": revision, "last_error": None, "next_attempt_at": now},
            where=and_(
                can_resume, Job.status == "cancelled", Job.last_error == STALE_CONFIRMATION,
                Job.next_attempt_at < seen, Job.attempts < MAX_ATTEMPTS,
                Job.message_id.is_(None), Job.sent_at.is_(None),
                Job.tenant_id == alert.tenant_id, Job.alert_id == alert.id,
                Job.target_id == target.id, Job.kind == kind,
            ),
        ))
        alert.escalated_level = max(alert.escalated_level or 0, tier)
    if (alert.escalated_level or 0) > previous_level:
        # Incident cards are rendered from Alert. Keep the escalation time in
        # their job body because subsequent edits overwrite sent_at, including
        # when several roles share the same chat and there is only one card.
        stamp = now.astimezone(ZoneInfo(tenant.timezone)).strftime("%H:%M")
        await db.execute(update(Job).where(Job.alert_id == alert.id).values(body=stamp))


async def queue_text(
    db: AsyncSession, target: Target, tenant_id: str | None, kind: str, key: str, body: str,
) -> None:
    await db.execute(insert(Job).values(
        dedupe_key=f"{kind}:{key}:{target.chat_id}", target_id=target.id,
        tenant_id=tenant_id, kind=kind, body=body,
    ).on_conflict_do_nothing(index_elements=["dedupe_key"]))


async def camera_health(
    tenant_id: str, camera_id: str, status: str, code: str | None = None,
) -> None:
    """Support-only notices, even during quiet hours. Never forward provider payloads."""
    if not cfg.TELEGRAM_BOT_TOKEN:
        return
    descriptions = {
        "online": "Связь восстановлена",
        "offline": "Нет связи",
        "encrypted": "Снимок зашифрован",
        "timeout": "Нет ответа от регистратора",
    }
    label = descriptions.get(status, "Сбой камеры")
    if code == "TOKEN":
        label = "Не удалось обновить токен Hik-Connect"
    elif code == "OPEN000555":
        label += " · OPEN000555"
    elif code == "OPEN000556":
        label = "Hik-Connect не удалось сделать снимок · OPEN000556. Повторяем автоматически"
    elif status == "timeout":
        label = {
            "DOWNLOAD": "Не удалось скачать снимок из облака",
            "NETWORK": "Сервер не получил ответ от Hik-Connect",
            "QUOTA": "Очередь запросов Hik-Connect недоступна",
            "STALE": "Hik-Connect повторяет старый снимок",
        }.get(code, "Нет свежего снимка от Hik-Connect")
        label += ". Повторяем автоматически"
    key = f"{tenant_id}:{camera_id}:{status[:16]}"
    redis = EventBus.get()._pub
    if redis is not None:
        try:
            if not await redis.set(f"tg:health:{key}", "1", nx=True, ex=300):
                return
        except Exception as exc:
            logger.warning("Support cooldown unavailable: {}", type(exc).__name__)
    async with AsyncSessionLocal.begin() as db:
        tenant = await db.get(Tenant, tenant_id)
        if not tenant or not tenant.is_active:
            return
        camera = await db.scalar(select(CameraRecord.name).where(
            CameraRecord.id == camera_id, CameraRecord.tenant_id == tenant_id,
        ))
        body = f"🔧 <b>{label}</b>\n{safe(tenant.name)} · {safe(camera or camera_id)}"
        key += f":{int(datetime.now(UTC).timestamp()) // 300}"
        for target in await recipients(db, tenant_id, ["support"]):
            await queue_text(db, target, tenant_id, "support", key, body)


async def _deliver(db: AsyncSession, api: TelegramAPI, job: Job, now: datetime) -> bool:
    target = await db.scalar(authorized_targets().where(Target.id == job.target_id)) if job.target_id else None
    if not target or target.tenant_id not in {job.tenant_id, None}:
        return False
    tenant = await db.get(Tenant, job.tenant_id) if job.tenant_id else None
    if job.tenant_id and (not tenant or not tenant.is_active):
        return False
    fields = {"chat_id": target.chat_id, "parse_mode": "HTML"}
    if job.kind == "test":
        # An explicit manual connectivity check may be requested outside the shift.
        # Never use a camera image, an incident, or a request-supplied message.
        if (job.alert_id is not None or job.tenant_id != target.tenant_id
                or now - utc(job.created_at) > timedelta(minutes=5)):
            return False
        name = safe(tenant.name) if tenant else "Вся сеть"
        body, photo = f"{TEST_BODY}\n{name} · {LABELS[target.role]}", None
    elif job.alert_id:
        alert = await db.get(Alert, job.alert_id)
        if not alert or not tenant or tenant.id != alert.tenant_id or target.role == "support":
            return False
        if not job.message_id:
            if (alert.status != "new" or alert.ended_at or job.sent_at
                    or job.kind != CARD_KIND.get(target.role)
                    or job.dedupe_key != f"incident:{alert.id}:{target.chat_id}"):
                return False
            if alert.remark_code and not is_open(tenant, now):
                return False
            if (alert.remark_code or job.kind in ("manager", "owner")) and level_due(alert, now) is None:
                if alert.last_seen_at and now - utc(alert.last_seen_at) > FRESH and is_open(tenant, now):
                    job.last_error = STALE_CONFIRMATION
                    # For a cancelled job this is the earliest time after which
                    # a new frame can make the original delivery eligible again.
                    job.next_attempt_at = now
                return False
        camera = await db.scalar(select(CameraRecord.name).where(
            CameraRecord.id == alert.camera_id, CameraRecord.tenant_id == alert.tenant_id,
        ))
        fields["reply_markup"] = controls(alert)
        body = caption(alert, tenant, camera or alert.camera_id, escalation_time=job.body)
        if job.message_id:
            method, key = ("editMessageCaption", "caption") if job.has_photo else ("editMessageText", "text")
            await api.call(method, message_id=job.message_id, **fields, **{key: body})
            return True
        photo = await read_photo(alert)
    else:
        if not job.body or now - utc(job.created_at) > timedelta(minutes=30):
            return False
        if tenant and job.kind != "support" and not is_open(tenant, now):
            return False
        body, photo = job.body, None

    fields["protect_content"] = True
    if photo and len(photo) <= 10_000_000:
        try:
            result = await api.call("sendPhoto", caption=body, photo=photo, **fields)
            job.message_id, job.has_photo = result["message_id"], True
            return True
        except TelegramError as exc:
            if exc.code != 400:
                raise
            # Invalid photo dimensions or unsupported format. Still deliver the alert.
    result = await api.call("sendMessage", text=body, **fields)
    job.message_id = result["message_id"]
    return True


def retry(job: Job, error: TelegramError, now: datetime) -> None:
    job.last_error = str(error)
    if not error.transient or job.attempts >= MAX_ATTEMPTS:
        job.status = "failed"
        return
    delay = max(error.retry_after, min(300, 2 ** job.attempts))
    job.next_attempt_at = now + timedelta(seconds=delay)


async def deliver_one(api: TelegramAPI) -> bool:
    """Keep the per-job row lock until delivery, bounded by the request timeout."""
    async with AsyncSessionLocal.begin() as db:
        now = datetime.now(UTC)
        job = await db.scalar(select(Job).where(
            Job.status == "pending", Job.next_attempt_at <= now,
        ).order_by(Job.next_attempt_at, Job.id).limit(1).with_for_update(skip_locked=True))
        if not job:
            return False
        job.attempts += 1
        first_send = job.message_id is None and job.sent_at is None
        try:
            async with asyncio.timeout(15):
                sent = await _deliver(db, api, job, now)
        except TelegramError as exc:
            retry(job, exc, datetime.now(UTC))
        except (TimeoutError, OSError):
            retry(job, TelegramError(0), datetime.now(UTC))
        else:
            job.status = "sent" if sent else "cancelled"
            if sent:
                job.sent_at, job.last_error = datetime.now(UTC), None
                if first_send:
                    job.first_sent_at = job.sent_at
        return True
