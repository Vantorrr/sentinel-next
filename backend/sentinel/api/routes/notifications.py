"""Tenant-scoped Telegram administration and authenticated webhook."""

import hmac
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.auth import TenantContext, get_current_tenant
from sentinel.core.config import get_settings
from sentinel.db.base import get_db
from sentinel.db.models.notifications import NotificationLog, NotificationTarget
from sentinel.db.models.tenant import Tenant, User
from sentinel.services.notifications import telegram
from sentinel.services.notifications.client import webhook_enabled
from sentinel.services.notifications.links import INVITE_TTL, make_invite

router = APIRouter(prefix="/notifications", tags=["notifications"])
cfg = get_settings()
DB = Annotated[AsyncSession, Depends(get_db)]
Auth = Annotated[TenantContext, Depends(get_current_tenant)]


def _scope(ctx: TenantContext, requested: str | None) -> str | None:
    if ctx.role == "superadmin":
        return requested or None
    if ctx.role != "admin" or not ctx.tenant_id or ctx.tenant_id == "__all__":
        raise HTTPException(403, "Управлять уведомлениями может администратор салона")
    if requested is not None and requested != ctx.tenant_id:
        raise HTTPException(403, "Нет доступа к этому салону")
    return ctx.tenant_id


class Invite(BaseModel):
    role: Literal["admin", "manager", "owner", "support"]
    network: bool = False


@router.get("/targets")
async def targets(db: DB, ctx: Auth, tenant_id: str | None = None) -> dict:
    scope = _scope(ctx, tenant_id)
    stmt = select(NotificationTarget).order_by(NotificationTarget.id)
    if scope is not None:
        stmt = stmt.where(NotificationTarget.tenant_id == scope)
    if ctx.telegram_role:
        stmt = stmt.where(NotificationTarget.user_id == ctx.user_id)
    bot = telegram.current
    enabled = bool(cfg.TELEGRAM_BOT_TOKEN)
    return {
        "enabled": enabled, "bot_username": bot.username if bot else None,
        "mode": ("webhook" if cfg.TELEGRAM_WEBHOOK_URL else "polling") if enabled else "disabled",
        "targets": [
            {"id": t.id, "chat_id": t.chat_id, "tenant_id": t.tenant_id, "role": t.role, "label": t.label}
            for t in await db.scalars(stmt)
        ],
    }


@router.post("/invites")
async def invite(body: Invite, db: DB, ctx: Auth, tenant_id: str | None = None) -> dict:
    scope = _scope(ctx, tenant_id)
    if body.network:
        if ctx.role != "superadmin" or body.role not in {"owner", "support"}:
            raise HTTPException(403, "Нет доступа к сетевым уведомлениям")
        scope = None
    elif scope:
        salon = await db.get(Tenant, scope)
        if not salon or not salon.is_active:
            raise HTTPException(404, "Активный салон не найден")
    else:
        raise HTTPException(422, "Выберите салон")
    bot = telegram.current
    if not bot or not bot.username:
        raise HTTPException(503, "Telegram-бот недоступен. Проверьте конфигурацию.")
    issuer = None
    if scope and ctx.role == "admin" and ctx.user_id and "@" not in ctx.user_id:
        user = await db.get(User, ctx.user_id)
        if not user or user.tenant_id != scope or not user.is_active:
            raise HTTPException(403, "Доступ отозван")
        if user.access_key_hash:
            if user.telegram_role != body.role:
                raise HTTPException(403, "Роль назначена при выдаче личного ключа")
            issuer = user.id
    try:
        token = await make_invite(scope, body.role, issuer)
    except Exception:
        raise HTTPException(503, "Сервис приглашений недоступен") from None
    return {
        "url": f"https://t.me/{bot.username}?start={token}",
        "group_url": f"https://t.me/{bot.username}?startgroup={token}",
        "expires_at": datetime.now(UTC) + timedelta(seconds=INVITE_TTL),
    }


@router.delete("/targets/{target_id}")
async def remove(target_id: int, db: DB, ctx: Auth, tenant_id: str | None = None) -> dict:
    scope = _scope(ctx, tenant_id)
    target = await db.get(NotificationTarget, target_id)
    if (not target or (scope is not None and target.tenant_id != scope)
            or (ctx.telegram_role and target.user_id != ctx.user_id)):
        raise HTTPException(404, "Получатель не найден")
    if target.role == "admin":
        await db.execute(update(Tenant).where(
            Tenant.id == target.tenant_id, Tenant.telegram_chat_id == target.chat_id,
        ).values(telegram_chat_id=None))
    await db.delete(target)
    await db.commit()
    return {"deleted": target_id}


@router.get("/logs")
async def logs(db: DB, ctx: Auth, tenant_id: str | None = None) -> dict:
    scope = _scope(ctx, tenant_id)
    stmt = select(NotificationLog).order_by(NotificationLog.id.desc()).limit(100)
    if scope is not None:
        stmt = stmt.where(NotificationLog.tenant_id == scope)
    if ctx.telegram_role:
        stmt = stmt.join(NotificationTarget).where(NotificationTarget.user_id == ctx.user_id)
    return {"logs": [
        {"id": row.id, "kind": row.kind, "status": row.status,
         "attempts": row.attempts, "last_error": row.last_error, "created_at": row.created_at,
         "target_id": row.target_id, "alert_id": row.alert_id}
        for row in await db.scalars(stmt)
    ]}


@router.post("/telegram/webhook")
async def webhook(request: Request) -> dict:
    token = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not webhook_enabled() or not hmac.compare_digest(token.encode(), cfg.TELEGRAM_WEBHOOK_SECRET.encode()):
        raise HTTPException(403, "Forbidden")
    if not telegram.current:
        raise HTTPException(503, "Telegram недоступен")
    update_body = await request.json()
    if not isinstance(update_body, dict) or not isinstance(update_body.get("update_id"), int):
        raise HTTPException(400, "Invalid update")
    await telegram.current.process(update_body)
    return {"ok": True}
