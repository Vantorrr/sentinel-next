"""One-time grants. Neither a tenant API key nor a JWT is sent to Telegram."""

import hashlib
import json
import re
import secrets

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.events import EventBus
from sentinel.db.models.notifications import NotificationTarget as Target
from sentinel.db.models.tenant import Tenant, User
from sentinel.services.notifications.cards import LABELS, safe

INVITE_TTL = 600


def _invite_key(token: str) -> str:
    return "tg:invite:" + hashlib.sha256(token.encode()).hexdigest()


async def make_invite(tenant_id: str | None, role: str, user_id: str | None = None) -> str:
    redis = EventBus.get()._pub
    if redis is None:
        raise RuntimeError("Redis unavailable")
    token = secrets.token_urlsafe(24)
    await redis.set(_invite_key(token), json.dumps([tenant_id, role, user_id]), ex=INVITE_TTL)
    return token


async def link(db: AsyncSession, token: str, chat: dict) -> str | None:
    redis = EventBus.get()._pub
    if redis is None or not re.fullmatch(r"[a-zA-Z0-9_-]{32}", token):
        return None
    data = await redis.getdel(_invite_key(token))
    if not data:
        return None
    # Two-field grants from the last deployment remain usable until expiry.
    tenant_id, role, *issuer = json.loads(data)
    user_id = issuer[0] if issuer else None
    if user_id:
        user = await db.scalar(select(User).where(
            User.id == user_id, User.tenant_id == tenant_id, User.is_active.is_(True),
            User.role == "admin", User.access_key_hash.is_not(None),
        ).with_for_update())
        if not user or not tenant_id:
            return None
    if tenant_id is None:
        if role not in ("owner", "support"):
            return None
        name = "Вся сеть"
    else:
        tenant = await db.get(Tenant, tenant_id)
        if not tenant or not tenant.is_active:
            return None
        name = tenant.name
    label = chat.get("title") or chat.get("first_name") or chat.get("username") or "Telegram"
    await db.execute(insert(Target).values(
        tenant_id=tenant_id, user_id=user_id, role=role, chat_id=str(chat["id"]), label=label[:128],
    ).on_conflict_do_nothing())
    return f"✅ <b>{safe(name)}</b> · {LABELS[role]}\nУведомления подключены."


async def unlink(db: AsyncSession, chat_id: str) -> None:
    await db.execute(delete(Target).where(Target.chat_id == chat_id))
    await db.execute(update(Tenant).where(Tenant.telegram_chat_id == chat_id).values(telegram_chat_id=None))


async def set_legacy_chat(db: AsyncSession, tenant: Tenant, chat_id: str | None) -> None:
    """Compatibility for the old superadmin endpoint. Only change the primary binding."""
    if tenant.telegram_chat_id == chat_id:
        return
    if tenant.telegram_chat_id:
        await db.execute(delete(Target).where(
            Target.chat_id == tenant.telegram_chat_id, Target.tenant_id == tenant.id,
            Target.role == "admin",
        ))
    tenant.telegram_chat_id = chat_id
    if chat_id:
        await db.execute(insert(Target).values(
            tenant_id=tenant.id, chat_id=chat_id, role="admin", label="Чат салона",
        ).on_conflict_do_nothing())
