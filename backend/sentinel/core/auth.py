"""
Multi-tenant authentication & authorization.

Auth methods (checked in order):
  1. API Key via `X-API-Key` header — for edge agents + scripts
     -> resolves tenant from `tenants.api_key`
  2. JWT Bearer token — for dashboard users
     -> contains tenant_id, role, user_id

Roles:
  - superadmin: sees all tenants, manages platform
  - admin: manages their own salon (cameras, persons, settings)
  - viewer: read-only access to their salon data

Public endpoints (no auth):
  - GET  /health, /health/detail
  - GET  /docs, /redoc, /openapi.json
  - POST /auth/login
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from loguru import logger
import bcrypt
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.config import get_settings
from sentinel.db.base import AsyncSessionLocal

cfg = get_settings()
TelegramRole = Literal["owner", "manager", "admin"]
_PERSONAL_PREFIX = "wa_"
# A dot cannot occur in a salon key (URL-safe base64).
_PLATFORM_PREFIX = "wa_net."

_ALGORITHM = "HS256"
_TOKEN_EXPIRE_HOURS = 72

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
_bearer = HTTPBearer(auto_error=False)

_DOC_PATHS = {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"} if cfg.DEBUG else set()
PUBLIC_PATHS = {"/health", "/health/detail"} | _DOC_PATHS


# ── Data classes ─────────────────────────────────────────────────────────────

@dataclass
class TenantContext:
    """Resolved auth context available to every route."""
    tenant_id: str
    role: str          # "superadmin" | "admin" | "viewer"
    user_id: str = ""
    tenant_name: str = ""
    telegram_role: str | None = None


class TokenPayload(BaseModel):
    sub: str               # user_id
    tenant_id: str
    role: str
    tenant_name: str = ""
    key_version: str | None = None
    exp: datetime | None = None


# ── Password helpers (bcrypt directly — passlib breaks on bcrypt>=4.1) ───────

def hash_password(raw: str) -> str:
    return bcrypt.hashpw(raw.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(raw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(raw.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# ── JWT helpers ──────────────────────────────────────────────────────────────

def create_access_token(
    user_id: str,
    tenant_id: str,
    role: str,
    tenant_name: str = "",
    expires_hours: int = _TOKEN_EXPIRE_HOURS,
    *,
    key_version: str | None = None,
) -> str:
    expire = datetime.now(timezone.utc) + timedelta(hours=expires_hours)
    payload = {
        "sub": user_id,
        "tenant_id": tenant_id,
        "role": role,
        "tenant_name": tenant_name,
        "exp": expire,
    }
    if key_version:
        payload["key_version"] = key_version
    return jwt.encode(payload, cfg.SECRET_KEY, algorithm=_ALGORITHM)


def verify_token(token: str) -> TokenPayload:
    try:
        data = jwt.decode(token, cfg.SECRET_KEY, algorithms=[_ALGORITHM])
        payload = TokenPayload(**data)
        if (not payload.tenant_id or not payload.exp or not payload.sub
                or payload.role not in {"superadmin", "admin", "viewer"}
                or (payload.role == "superadmin") != (payload.tenant_id == "__all__")):
            raise JWTError("Некорректная область доступа")
        return payload
    except (ValueError, JWTError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный токен",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ── Resolve tenant from API key (DB lookup) ──────────────────────────────────

def _key_digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_personal_key() -> tuple[str, str]:
    """Generate a 256-bit bearer secret. Only the indexed digest is persisted."""
    key = _PERSONAL_PREFIX + secrets.token_urlsafe(32)
    return key, _key_digest(key)


async def _personal_login(key: str) -> LoginResponse:
    from sentinel.db.models.tenant import Tenant, User

    async with AsyncSessionLocal() as db, db.begin():
        if key.startswith(_PLATFORM_PREFIX):
            user = await db.scalar(select(User).where(
                User.access_key_hash == _key_digest(key), User.role == "superadmin",
                User.tenant_id.is_(None), User.is_active.is_(True),
                User.telegram_role.is_(None), User.id != "superadmin",
            ))
            if not user:
                raise HTTPException(401, "Неверный ключ")
            user.last_login = datetime.now(timezone.utc)
            return LoginResponse(
                access_token=create_access_token(
                    user.id, "__all__", user.role, "Platform", expires_hours=12,
                    key_version=_key_digest(user.access_key_hash),
                ),
                user={"id": user.id, "email": user.email, "name": user.name,
                      "role": user.role, "tenant_id": "__all__", "tenant_name": "Platform"},
                expires_in=12 * 3600,
            )
        row = (await db.execute(
            select(User, Tenant.name)
            .join(Tenant, Tenant.id == User.tenant_id)
            .where(
                User.access_key_hash == _key_digest(key),
                User.is_active.is_(True), Tenant.is_active.is_(True),
                User.role == "admin", User.telegram_role.in_(("owner", "manager", "admin")),
            )
        )).one_or_none()
        if not row:
            raise HTTPException(401, "Неверный ключ")
        user, salon_name = row
        user.last_login = datetime.now(timezone.utc)
        return LoginResponse(
            access_token=create_access_token(user.id, user.tenant_id, user.role, salon_name),
            user={
                "id": user.id, "email": "", "name": user.name, "role": user.role,
                "tenant_id": user.tenant_id, "tenant_name": salon_name,
                "telegram_role": user.telegram_role,
            },
        )


async def _resolve_tenant_by_api_key(api_key: str) -> TenantContext | None:
    if api_key == "sk-legacy-placeholder" or api_key.startswith(_PERSONAL_PREFIX):
        return None
    from sentinel.db.models.tenant import Tenant
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Tenant).where(Tenant.api_key == api_key, Tenant.is_active == True)  # noqa: E712
        )
        tenant = result.scalar_one_or_none()
        if tenant:
            return TenantContext(
                tenant_id=tenant.id,
                role="admin",
                user_id=f"agent@{tenant.slug}",
                tenant_name=tenant.name,
            )
    return None


async def _active_context(token: str) -> TenantContext:
    """Check that the previously issued JWT still belongs to this user and salon."""
    from sentinel.db.models.tenant import Tenant, User

    p = verify_token(token)
    if p.role == "superadmin" and p.sub == "superadmin":
        return TenantContext(p.tenant_id, p.role, p.sub, p.tenant_name)
    async with AsyncSessionLocal() as db:
        if p.role != "superadmin":
            salon = await db.get(Tenant, p.tenant_id)
            if not salon or not salon.is_active:
                raise HTTPException(401, "Салон отключён")
            if p.role == "admin" and p.sub == f"agent@{salon.slug}":
                return TenantContext(salon.id, p.role, p.sub, salon.name)
        user = await db.get(User, p.sub)
        if (not user or not user.is_active or user.role != p.role
                or (user.tenant_id or "__all__") != p.tenant_id):
            raise HTTPException(401, "Доступ изменён. Войдите заново.")
        if p.key_version is not None and (
            p.role != "superadmin" or user.tenant_id is not None or not user.access_key_hash
            or user.telegram_role is not None
            or not secrets.compare_digest(p.key_version, _key_digest(user.access_key_hash))
        ):
            raise HTTPException(401, "Ключ отозван. Войдите заново.")
        return TenantContext(p.tenant_id, p.role, p.sub, p.tenant_name, user.telegram_role)


# ── Dependencies ─────────────────────────────────────────────────────────────

async def get_current_tenant(
    request: Request,
    api_key: str | None = Depends(_api_key_header),
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> TenantContext:
    """
    Resolve auth context. Used by all protected routes.
    Returns TenantContext with tenant_id and role.
    """
    # Method 1: SECRET_KEY = superadmin passthrough
    if api_key and api_key == cfg.SECRET_KEY:
        return TenantContext(
            tenant_id="__all__",
            role="superadmin",
            user_id="superadmin",
            tenant_name="Platform",
        )

    # Method 2: Tenant API key (edge agents, scripts)
    if api_key:
        ctx = await _resolve_tenant_by_api_key(api_key)
        if ctx:
            return ctx

    # Method 3: Bearer JWT (dashboard users)
    if bearer and bearer.credentials:
        return await _active_context(bearer.credentials)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Требуется авторизация. Передайте X-API-Key или Bearer token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def require_superadmin(
    tenant: TenantContext = Depends(get_current_tenant),
) -> TenantContext:
    if tenant.role != "superadmin":
        raise HTTPException(status_code=403, detail="Superadmin access required")
    return tenant


async def require_ws_auth(
    websocket: WebSocket,
    token: str | None = Query(default=None),
) -> TenantContext:
    if not token:
        if cfg.DEMO_MODE:
            return TenantContext(tenant_id="legacy", role="admin", user_id="demo")
        await websocket.close(code=4001, reason="Token required: ?token=<JWT>")
        raise HTTPException(status_code=401, detail="WS auth required")

    # SECRET_KEY = superadmin
    if token == cfg.SECRET_KEY:
        return TenantContext(
            tenant_id="__all__", role="superadmin",
            user_id="superadmin", tenant_name="Platform",
        )

    # Try as tenant API key
    ctx = await _resolve_tenant_by_api_key(token)
    if ctx:
        return ctx

    # Try as JWT
    try:
        return await _active_context(token)
    except HTTPException:
        await websocket.close(code=4001, reason="Invalid token")
        raise


# ── Auth router ──────────────────────────────────────────────────────────────

auth_router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = _TOKEN_EXPIRE_HOURS * 3600
    user: dict


@auth_router.post("/login", response_model=LoginResponse)
async def login(req: LoginRequest) -> LoginResponse:
    """Authenticate with email + password, receive JWT."""
    from sentinel.db.models.tenant import User, Tenant

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(User).where(
                User.email == req.email, User.is_active.is_(True),
                User.access_key_hash.is_(None) | ((User.role == "superadmin") & User.tenant_id.is_(None)),
            )
        )
        user = result.scalar_one_or_none()

        if not user or not verify_password(req.password, user.password_hash):
            raise HTTPException(status_code=401, detail="Неверный email или пароль")

        tenant_name = ""
        tenant_id = user.tenant_id or ""

        if (user.role == "superadmin") != (user.tenant_id is None):
            raise HTTPException(403, "Проверьте права пользователя")
        if user.role == "superadmin":
            tenant_id = "__all__"
            tenant_name = "Platform"

        if user.tenant_id:
            t = await session.get(Tenant, user.tenant_id)
            if not t or not t.is_active:
                raise HTTPException(403, "Салон отключён")
            tenant_name = t.name

        # Update last_login
        await session.execute(
            update(User)
            .where(User.id == user.id)
            .values(last_login=datetime.now(timezone.utc))
        )
        await session.commit()

    token = create_access_token(
        user_id=user.id,
        tenant_id=tenant_id,
        role=user.role,
        tenant_name=tenant_name,
    )

    logger.info("🔐 Login: {} ({})", user.email, user.role)

    return LoginResponse(
        access_token=token,
        user={
            "id": user.id,
            "email": user.email,
            "name": user.name,
            "role": user.role,
            "tenant_id": tenant_id,
            "tenant_name": tenant_name,
        },
    )


class LegacyApiKeyLogin(BaseModel):
    api_key: str


@auth_router.post("/token", response_model=LoginResponse)
async def legacy_token(req: LegacyApiKeyLogin) -> LoginResponse:
    """Exchange a personal, tenant or platform credential for a scoped JWT."""
    key = req.api_key.strip()
    if key.startswith(_PERSONAL_PREFIX) and key != cfg.SECRET_KEY:
        return await _personal_login(key)
    ctx = await _resolve_tenant_by_api_key(key)
    if not ctx:
        # Fallback: check if it matches SECRET_KEY (superadmin)
        if key == cfg.SECRET_KEY:
            token = create_access_token(
                user_id="superadmin",
                tenant_id="__all__",
                role="superadmin",
                tenant_name="Platform",
            )
            return LoginResponse(
                access_token=token,
                user={
                    "id": "superadmin",
                    "email": "admin@sentinel.ai",
                    "name": "Superadmin",
                    "role": "superadmin",
                    "tenant_id": "__all__",
                    "tenant_name": "Platform",
                },
            )
        raise HTTPException(status_code=401, detail="Неверный ключ")

    token = create_access_token(
        user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        role=ctx.role,
        tenant_name=ctx.tenant_name,
    )
    return LoginResponse(
        access_token=token,
        user={
            "id": ctx.user_id,
            "email": "",
            "name": ctx.tenant_name,
            "role": ctx.role,
            "tenant_id": ctx.tenant_id,
            "tenant_name": ctx.tenant_name,
        },
    )


@auth_router.get("/me")
async def me(tenant: TenantContext = Depends(get_current_tenant)) -> dict:
    """Return current user info from token."""
    return {
        "user_id": tenant.user_id,
        "tenant_id": tenant.tenant_id,
        "tenant_name": tenant.tenant_name,
        "role": tenant.role,
        "telegram_role": tenant.telegram_role,
    }
