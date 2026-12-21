"""Private, per-user browser notifications for salon admins."""
import asyncio
import base64
import json
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from sentinel.core.auth import TenantContext, get_current_tenant
from sentinel.core.config import get_settings
from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.person import Alert
from sentinel.db.models.tenant import PushSubscription, Tenant, User

cfg = get_settings()
router = APIRouter(prefix="/push", tags=["push"])
_tasks: set[asyncio.Task] = set()
_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com",
          "wns.windows.com", "notify.windows.com")


class Endpoint(BaseModel):
    endpoint: str = Field(max_length=4096)


class Keys(BaseModel):
    auth: str = Field(max_length=32)
    p256dh: str = Field(max_length=100)


class Subscription(Endpoint):
    keys: Keys


def _validate(body: Subscription) -> None:
    try:
        uri = urlsplit(body.endpoint)
        if (uri.scheme != "https" or uri.port not in (443, None) or uri.username is not None
                or not uri.path or uri.fragment or not uri.hostname
                or not any(uri.hostname == host or uri.hostname.endswith("." + host) for host in _HOSTS)
                or "\\" in body.endpoint):
            raise ValueError
        for key, size in ((body.keys.auth, 16), (body.keys.p256dh, 65)):
            if len(base64.b64decode(key.rstrip("=") + "==="[:(-len(key.rstrip("="))) % 4],
                                    altchars=b"-_", validate=True)) != size:
                raise ValueError
    except (ValueError, UnicodeError):
        raise HTTPException(422, "Некорректная подписка браузера.") from None


@router.get("/key")
async def key(ctx: TenantContext = Depends(get_current_tenant)) -> dict:
    configured = cfg.VAPID_PRIVATE_KEY and cfg.VAPID_CONTACT and cfg.VAPID_PUBLIC_KEY
    return {"public_key": configured or None, "eligible": ctx.role == "admin" and "@" not in ctx.user_id}


@router.post("/subscriptions")
async def subscribe(body: Subscription, ctx: TenantContext = Depends(get_current_tenant)) -> dict:
    _validate(body)
    if not (await key(ctx))["public_key"]:
        raise HTTPException(503, "Web Push ещё не настроен")
    async with AsyncSessionLocal() as db:
        user = await db.get(User, ctx.user_id)
        if not user or not user.is_active or user.tenant_id != ctx.tenant_id or user.role != "admin":
            raise HTTPException(403, "Войдите как администратор салона по почте.")
        existing = (await db.scalars(select(PushSubscription).where(
            PushSubscription.endpoint == body.endpoint))).first()
        if existing and existing.user_id != ctx.user_id:
            raise HTTPException(409, "Сначала отключите прежнюю подписку в браузере.")
        row = existing or PushSubscription(user_id=user.id, endpoint=body.endpoint)
        row.auth, row.p256dh = body.keys.auth, body.keys.p256dh
        db.add(row)
        await db.commit()
    return {"enabled": True}


@router.delete("/subscriptions")
async def unsubscribe(body: Endpoint, ctx: TenantContext = Depends(get_current_tenant)) -> dict:
    async with AsyncSessionLocal() as db:
        await db.execute(delete(PushSubscription).where(
            PushSubscription.user_id == ctx.user_id, PushSubscription.endpoint == body.endpoint))
        await db.commit()
    return {"enabled": False}


async def _fanout(tenant_id: str, incident_id: int) -> None:
    from pywebpush import WebPushException, webpush
    try:
        async with AsyncSessionLocal() as db:
            rows = list(await db.scalars(select(PushSubscription).join(User).join(Tenant).where(
                User.is_active.is_(True), User.tenant_id == tenant_id, User.role == "admin",
                Tenant.is_active.is_(True))))
        for row in rows:
            try:
                await asyncio.to_thread(
                    webpush, subscription_info={"endpoint": row.endpoint,
                                                "keys": {"auth": row.auth, "p256dh": row.p256dh}},
                    data=json.dumps({"title": "Sentinel", "body": "Новое замечание по смене",
                                     "tag": f"incident-{incident_id}", "url": f"/?incident={incident_id}"}),
                    vapid_private_key=cfg.VAPID_PRIVATE_KEY, vapid_claims={"sub": cfg.VAPID_CONTACT},
                    timeout=8, ttl=180,
                )
            except WebPushException as exc:
                if getattr(exc.response, "status_code", None) in (404, 410):
                    async with AsyncSessionLocal() as db:
                        await db.execute(delete(PushSubscription).where(PushSubscription.id == row.id))
                        await db.commit()
                else:
                    logger.warning("Push delivery failed for subscription {}", row.id)
    except Exception as exc:
        logger.warning("Web Push unavailable ({})", type(exc).__name__)


async def deliver(alert: Alert) -> None:
    if (alert.severity not in ("critical", "high") or alert.status != "new"
            or not (cfg.VAPID_PRIVATE_KEY and cfg.VAPID_PUBLIC_KEY and cfg.VAPID_CONTACT)):
        return
    task = asyncio.create_task(_fanout(alert.tenant_id, alert.id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
