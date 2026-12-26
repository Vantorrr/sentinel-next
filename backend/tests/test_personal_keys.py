"""Access-key issuance, salon boundaries, compatibility and hard revocation."""

import os
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from sentinel.api.routes.admin import PersonalKeyRequest, router
from sentinel.core import auth
from sentinel.db.base import get_db
from sentinel.db.models.tenant import Tenant, User

DB_URL = os.getenv("EDGE_TEST_DATABASE_URL")


def test_key_generated_once_and_invalid_roles():
    first, digest = auth.new_personal_key()
    second, _ = auth.new_personal_key()
    assert first.startswith("wa_") and len(first) == 46 and first != second
    assert len(digest) == 64 and first not in digest
    for name, role in (("", "owner"), ("  ", "admin"), ("a", "support"), ("b", "superadmin")):
        with pytest.raises(ValidationError):
            PersonalKeyRequest(name=name, telegram_role=role)


@pytest.mark.skipif(not DB_URL, reason="Use EDGE_TEST_DATABASE_URL for isolated migrated PostgreSQL")
@pytest.mark.parametrize("role", ["owner", "manager", "admin"])
async def test_personal_key_scope_and_revoke(monkeypatch, role):
    engine = create_async_engine(DB_URL)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(auth, "AsyncSessionLocal", sessions)

    async def db():
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(router)
    app.include_router(auth.auth_router)
    app.dependency_overrides[get_db] = db
    first, second = str(uuid4()), str(uuid4())
    path = "/admin/tenants/" + first
    platform = {"X-API-Key": auth.cfg.SECRET_KEY}
    op = {"name": "  Оператор  ", "telegram_role": role}
    try:
        async with sessions.begin() as session:
            salon = Tenant(id=first, name="А", slug=first)
            session.add_all([salon, Tenant(id=second, name="Б", slug=second)])
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(path + "/access-keys", headers=platform, json=op)
            assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
            issued = response.json()
            key = issued["access_key"]
            uid = issued["id"]
            assert issued["name"] == "Оператор" and issued["telegram_role"] == role
            async with sessions.begin() as session:
                operator = await session.get(User, uid)
                assert operator.access_key_hash == auth._key_digest(key)
                assert operator.email.endswith(".invalid")
                assert not auth.verify_password(key, operator.password_hash)
                await session.execute(text("""
                    INSERT INTO notification_targets (tenant_id, user_id, chat_id, role, label)
                    VALUES (:tid, :uid, '123456', :role, 'Test')
                """), {"tid": first, "uid": uid, "role": role})
            detail = await client.get(path, headers=platform)
            assert key not in detail.text and operator.access_key_hash not in detail.text
            assert detail.json()["users"][0]["telegram_role"] == role
            login = await client.post("/auth/token", json={"api_key": key})
            user = login.json()["user"]
            assert user["id"] == uid and user["name"] == "Оператор" and user["tenant_id"] == first
            assert user["telegram_role"] == role and user["role"] == "admin"
            bearer = {"Authorization": "Bearer " + login.json()["access_token"]}
            me = (await client.get("/auth/me", headers=bearer)).json()
            assert me["user_id"] == uid and me["telegram_role"] == role
            assert (await client.post(path + "/access-keys", headers=bearer, json=op)).status_code == 403
            assert (await client.get("/admin/tenants/" + second, headers=bearer)).status_code == 403
            assert (await client.delete(
                f"/admin/tenants/{second}/users/{uid}", headers=platform,
            )).status_code == 404
            async with sessions.begin() as session:
                (await session.get(Tenant, first)).is_active = False
            assert (await client.post("/auth/token", json={"api_key": key})).status_code == 401
            assert (await client.get("/auth/me", headers=bearer)).status_code == 401
            async with sessions.begin() as session:
                (await session.get(Tenant, first)).is_active = True
            assert (await client.delete(f"{path}/users/{uid}", headers=platform)).status_code == 200
            assert (await client.post("/auth/token", json={"api_key": key})).status_code == 401
            assert (await client.get("/auth/me", headers=bearer)).status_code == 401
            async with sessions() as session:
                assert await session.get(User, uid) is None
                assert not await session.scalar(text(
                    "SELECT count(*) FROM notification_targets WHERE user_id = :uid"
                ), {"uid": uid})
            for raw, expected in ((salon.api_key, "admin"), (auth.cfg.SECRET_KEY, "superadmin")):
                legacy = await client.post("/auth/token", json={"api_key": raw})
                assert legacy.json()["user"]["role"] == expected
    finally:
        async with sessions.begin() as session:
            await session.execute(delete(Tenant).where(Tenant.id.in_([first, second])))
        await engine.dispose()
