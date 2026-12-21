"""Admin API — superadmin-only tenant & user management."""

from __future__ import annotations

import secrets
import uuid
from typing import Literal
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.auth import TelegramRole, TenantContext, hash_password, new_personal_key, require_superadmin
from sentinel.db.base import get_db
from sentinel.db.models.camera import CameraRecord
from sentinel.db.models.notifications import NotificationLog, NotificationTarget
from sentinel.db.models.person import Alert, Visit
from sentinel.db.models.tenant import AgentRegistration, Tenant, User
from sentinel.db.models.zone import Zone
from sentinel.services.analytics.rules import Schedule, is_open

router = APIRouter(prefix="/admin", tags=["admin"])


# ── Schemas ──────────────────────────────────────────────────────────────────

class CreateTenantRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=255)
    slug: str = Field(min_length=1, max_length=64)
    plan: str = "pro"
    max_cameras: int = Field(default=8, ge=1)
    contact_email: str | None = Field(default=None, max_length=255)
    hours: Schedule | None = None
    contact_phone: str | None = None
    address: str | None = None


class CreateTenantResponse(BaseModel):
    id: str
    name: str
    slug: str
    api_key: str
    plan: str
    max_cameras: int


class TenantSummary(BaseModel):
    id: str
    name: str
    slug: str
    plan: str
    max_cameras: int
    is_active: bool
    created_at: str
    users_count: int = 0
    agents_count: int = 0
    visits_today: int = 0
    personal_keys: int = 0
    owner_keys: int = 0
    shift_chats: int = 0
    confirmed_chats: int = 0
    reception_camera_ids: list[str] = Field(default_factory=list)
    entrance_camera_ids: list[str] = Field(default_factory=list)
    timezone: str
    closed: bool
    working_now: bool


class PersonalKeyRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    telegram_role: TelegramRole


class IssuedKey(PersonalKeyRequest):
    id: str
    access_key: str = Field(repr=False)


class CreateUserRequest(BaseModel):
    email: str
    password: str
    name: str = ""
    role: Literal["admin", "viewer"] = "admin"


class UserResponse(BaseModel):
    id: str
    email: str
    name: str
    role: str
    is_active: bool
    tenant_id: str | None


class GlobalStats(BaseModel):
    total_tenants: int
    active_tenants: int
    total_users: int
    total_agents: int
    agents_online: int
    total_visits_today: int
    total_alerts_today: int


# ── Tenant CRUD ──────────────────────────────────────────────────────────────

@router.post("/tenants", response_model=CreateTenantResponse, status_code=201)
async def create_tenant(
    req: CreateTenantRequest,
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> CreateTenantResponse:
    existing = await db.execute(select(Tenant).where(Tenant.slug == req.slug))
    if existing.scalar_one_or_none():
        raise HTTPException(400, "Код уже занят. Уточните адрес или измените код салона.")

    tenant = Tenant(
        id=str(uuid.uuid4()),
        name=req.name,
        slug=req.slug,
        api_key=f"sk-{secrets.token_hex(24)}",
        plan=req.plan,
        max_cameras=req.max_cameras,
        contact_email=req.contact_email,
        contact_phone=req.contact_phone,
        address=req.address,
    )
    if req.hours is not None:
        tenant.timezone = req.hours.timezone
        tenant.schedule = req.hours.schedule
        tenant.closed = req.hours.closed
    db.add(tenant)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Не удалось создать салон. Проверьте уникальность кода.") from None
    await db.refresh(tenant)
    logger.info("🏢 Tenant created: {} ({})", tenant.name, tenant.slug)
    return CreateTenantResponse(
        id=tenant.id, name=tenant.name, slug=tenant.slug,
        api_key=tenant.api_key, plan=tenant.plan, max_cameras=tenant.max_cameras,
    )


@router.get("/tenants", response_model=list[TenantSummary])
async def list_tenants(
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> list[TenantSummary]:
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    result = await db.execute(select(Tenant).order_by(Tenant.created_at.desc()))
    tenants = result.scalars().all()
    # Keep query count constant as the directory grows. Never expose a chat ID or a key here.
    personal = User.is_active.is_(True) & User.access_key_hash.is_not(None)
    users = {tid: (n, keys, owners) for tid, n, keys, owners in await db.execute(
        select(User.tenant_id, func.count(), func.count().filter(personal),
               func.count().filter(personal, User.telegram_role == "owner")).group_by(User.tenant_id)
    )}
    agents = dict((await db.execute(
        select(AgentRegistration.tenant_id, func.count()).group_by(AgentRegistration.tenant_id)
    )).all())
    visits = dict((await db.execute(
        select(Visit.tenant_id, func.count()).where(Visit.entered_at >= today_start).group_by(Visit.tenant_id)
    )).all())
    delivered = select(NotificationLog.id).where(
        NotificationLog.target_id == NotificationTarget.id,
        NotificationLog.tenant_id == NotificationTarget.tenant_id,
        NotificationLog.status == "sent", NotificationLog.message_id.is_not(None),
    ).exists()
    chats = {tid: (n, sent) for tid, n, sent in await db.execute(
        select(NotificationTarget.tenant_id, func.count(), func.count().filter(delivered))
        .where(NotificationTarget.role == "admin", NotificationTarget.tenant_id.is_not(None))
        .group_by(NotificationTarget.tenant_id)
    )}
    zone_types: dict[str, dict[str, set[str]]] = {}
    for tid, camera_id, kind, required in await db.execute(
        select(Zone.tenant_id, Zone.camera_id, Zone.zone_type, Zone.staff_required)
        .join(CameraRecord, (Zone.camera_id == CameraRecord.id) & (Zone.tenant_id == CameraRecord.tenant_id))
        .where(Zone.is_active.is_(True), CameraRecord.enabled.is_(True),
               Zone.zone_type.in_(["entrance", "reception", "staff_desk"]))
    ):
        if kind != "reception" or required:
            zone_types.setdefault(tid, {}).setdefault(camera_id, set()).add(kind)
    out: list[TenantSummary] = []
    for t in tenants:
        n, keys, owners = users.get(t.id, (0, 0, 0))
        count, sent = chats.get(t.id, (0, 0))
        zones = zone_types.get(t.id, {})
        out.append(TenantSummary(
            id=t.id, name=t.name, slug=t.slug, plan=t.plan,
            max_cameras=t.max_cameras, is_active=t.is_active,
            created_at=t.created_at.isoformat() if t.created_at else "",
            users_count=n, personal_keys=keys, owner_keys=owners,
            agents_count=agents.get(t.id, 0), visits_today=visits.get(t.id, 0),
            shift_chats=count, confirmed_chats=sent,
            reception_camera_ids=sorted(k for k, v in zones.items() if {"reception", "staff_desk"} <= v),
            entrance_camera_ids=sorted(k for k, v in zones.items() if "entrance" in v),
            timezone=t.timezone, closed=t.closed, working_now=is_open(t, now),
        ))
    return out


@router.get("/tenants/{tenant_id}")
async def get_tenant(
    tenant_id: str,
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")

    users = await db.execute(select(User).where(User.tenant_id == tenant_id))
    agents = await db.execute(select(AgentRegistration).where(AgentRegistration.tenant_id == tenant_id))

    return {
        "id": tenant.id,
        "name": tenant.name,
        "slug": tenant.slug,
        "api_key": tenant.api_key,
        "plan": tenant.plan,
        "max_cameras": tenant.max_cameras,
        "is_active": tenant.is_active,
        "contact_email": tenant.contact_email,
        "contact_phone": tenant.contact_phone,
        "address": tenant.address,
        "created_at": tenant.created_at.isoformat() if tenant.created_at else "",
        "users": [
            {"id": u.id, "email": "" if u.access_key_hash else u.email, "name": u.name,
             "role": u.role, "is_active": u.is_active, "telegram_role": u.telegram_role}
            for u in users.scalars()
        ],
        "agents": [
            {
                "id": a.id, "agent_name": a.agent_name, "hostname": a.hostname,
                "status": a.status, "cameras_count": a.cameras_count,
                "last_heartbeat": a.last_heartbeat.isoformat() if a.last_heartbeat else None,
            }
            for a in agents.scalars()
        ],
    }


@router.put("/tenants/{tenant_id}")
async def update_tenant(
    tenant_id: str,
    body: dict,
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")

    allowed = {"name", "plan", "max_cameras", "is_active", "contact_email", "contact_phone", "address", "notes"}
    for k, v in body.items():
        if k in allowed:
            setattr(tenant, k, v)

    await db.commit()
    return {"updated": tenant_id}


@router.post("/tenants/{tenant_id}/regenerate-key")
async def regenerate_api_key(
    tenant_id: str,
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")

    new_key = f"sk-{secrets.token_hex(24)}"
    tenant.api_key = new_key
    await db.commit()
    logger.warning("🔑 API key regenerated for tenant {}", tenant.slug)
    return {"api_key": new_key}


# ── Telegram ─────────────────────────────────────────────────────────────────

class TelegramUpdate(BaseModel):
    tenant_id: str
    telegram_chat_id: str | None = None


@router.put("/telegram")
async def set_telegram(
    body: TelegramUpdate,
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Set telegram_chat_id for a specific tenant."""
    tenant = await db.get(Tenant, body.tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    from sentinel.services.notifications.links import set_legacy_chat

    chat_id = (body.telegram_chat_id or "").strip() or None
    if chat_id and (len(chat_id) > 20 or not chat_id.removeprefix("-").isdigit()):
        raise HTTPException(422, "Требуется числовой идентификатор чата")
    await set_legacy_chat(db, tenant, chat_id)
    await db.commit()
    return {"updated": body.tenant_id}


@router.delete("/tenants/{tenant_id}")
async def delete_tenant(
    tenant_id: str,
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Delete tenant and all associated data (CASCADE)."""
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    slug = tenant.slug
    await db.delete(tenant)
    await db.commit()
    logger.warning("🗑️ Tenant deleted: {} ({})", tenant.name, slug)
    return {"deleted": tenant_id}


# ── User management ──────────────────────────────────────────────────────────

@router.post("/tenants/{tenant_id}/access-keys", response_model=IssuedKey, status_code=201)
async def create_access_key(
    tenant_id: str,
    req: PersonalKeyRequest,
    response: Response,
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> IssuedKey:
    tenant = await db.get(Tenant, tenant_id)
    if not tenant or not tenant.is_active:
        raise HTTPException(404, "Активный салон не найден")
    user_id = str(uuid.uuid4())
    key, digest = new_personal_key()
    # These accounts have no password credential. All three Telegram roles
    # are salon administrators in the web cabinet, never network operators.
    db.add(User(
        id=user_id, tenant_id=tenant_id, name=req.name,
        email=f"{user_id}@access.invalid", password_hash="!",
        role="admin", telegram_role=req.telegram_role, access_key_hash=digest, is_active=True,
    ))
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return IssuedKey(id=user_id, access_key=key, name=req.name, telegram_role=req.telegram_role)


@router.post("/tenants/{tenant_id}/users", response_model=UserResponse, status_code=201)
async def create_user(
    tenant_id: str,
    req: CreateUserRequest,
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "Tenant not found")

    existing = await db.execute(select(User).where(User.email == req.email))
    if existing.scalar_one_or_none():
        raise HTTPException(400, f"Email '{req.email}' already registered")

    user = User(
        id=str(uuid.uuid4()),
        tenant_id=tenant_id,
        email=req.email,
        password_hash=hash_password(req.password),
        name=req.name,
        role=req.role,
        is_active=True,
    )
    db.add(user)
    await db.commit()
    logger.info("👤 User created: {} for tenant {}", req.email, tenant.slug)
    return UserResponse(
        id=user.id, email=user.email, name=user.name,
        role=user.role, is_active=True, tenant_id=tenant_id,
    )


@router.delete("/tenants/{tenant_id}/users/{user_id}")
async def delete_user(
    tenant_id: str,
    user_id: str,
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Delete a user from a tenant."""
    user = await db.get(User, user_id)
    if not user or user.tenant_id != tenant_id:
        raise HTTPException(404, "User not found")
    email = user.email
    await db.delete(user)
    await db.commit()
    logger.info("👤 User deleted: {} from tenant {}", email, tenant_id)
    return {"deleted": user_id}


# ── Global stats ─────────────────────────────────────────────────────────────

@router.get("/stats", response_model=GlobalStats)
async def global_stats(
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> GlobalStats:
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    total_tenants = (await db.execute(select(func.count()).select_from(Tenant))).scalar() or 0
    active_tenants = (await db.execute(
        select(func.count()).select_from(Tenant).where(Tenant.is_active == True)  # noqa: E712
    )).scalar() or 0
    total_users = (await db.execute(select(func.count()).select_from(User))).scalar() or 0
    total_agents = (await db.execute(select(func.count()).select_from(AgentRegistration))).scalar() or 0
    agents_online = (await db.execute(
        select(func.count()).select_from(AgentRegistration).where(AgentRegistration.status == "online")
    )).scalar() or 0
    visits_today = (await db.execute(
        select(func.count()).select_from(Visit).where(Visit.entered_at >= today_start)
    )).scalar() or 0
    alerts_today = (await db.execute(
        select(func.count()).select_from(Alert).where(Alert.created_at >= today_start)
    )).scalar() or 0

    return GlobalStats(
        total_tenants=total_tenants,
        active_tenants=active_tenants,
        total_users=total_users,
        total_agents=total_agents,
        agents_online=agents_online,
        total_visits_today=visits_today,
        total_alerts_today=alerts_today,
    )
