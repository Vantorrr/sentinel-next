"""Authentication tests."""

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_login_superadmin(client: AsyncClient):
    resp = await client.post("/auth/login", json={
        "email": "admin@sentinel.ai",
        "password": "admin",
    })
    assert resp.status_code == 200
    data = resp.json()
    assert "access_token" in data
    assert data["user"]["role"] == "superadmin"


@pytest.mark.asyncio
async def test_login_wrong_password(client: AsyncClient):
    resp = await client.post("/auth/login", json={
        "email": "admin@sentinel.ai",
        "password": "wrongpassword",
    })
    assert resp.status_code in (401, 400)


@pytest.mark.asyncio
async def test_protected_route_without_token(client: AsyncClient):
    resp = await client.get("/api/v1/cameras/")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_platform_key_is_bound_to_an_existing_active_operator(client: AsyncClient):
    import secrets
    from uuid import uuid4

    from sqlalchemy import delete, update

    from sentinel.core.auth import _key_digest, _PLATFORM_PREFIX, hash_password
    from sentinel.core.operator_key import configure
    from sentinel.db.base import AsyncSessionLocal
    from sentinel.db.models.tenant import User

    uid = str(uuid4())
    email = f"{uid}@example.invalid"
    key = _PLATFORM_PREFIX + secrets.token_urlsafe(32)
    login = {"email": email, "password": secrets.token_urlsafe(24)}
    async with AsyncSessionLocal.begin() as db:
        db.add(User(id=uid, email=email, name="Operator", role="superadmin", tenant_id=None,
                    password_hash=hash_password(login["password"])))
    try:
        async def change(**values):
            async with AsyncSessionLocal.begin() as db:
                await db.execute(update(User).where(User.id == uid).values(**values))

        async def exchange():
            return await client.post("/auth/token", json={"api_key": key})

        with pytest.raises(ValueError):
            await configure(email, key)
        await configure(email, _key_digest(key))
        with pytest.raises(ValueError):
            await configure(email, _key_digest(key + "replacement"))
        session = (await exchange()).json()
        assert session["user"]["role"] == "superadmin" and session["user"]["id"] == uid
        assert session["expires_in"] == 43200
        assert "access_key_hash" not in session["user"]
        headers = {"Authorization": "Bearer " + session["access_token"]}
        assert (await client.get("/admin/tenants", headers=headers)).status_code == 200
        assert (await client.get("/admin/tenants", headers={"X-API-Key": key})).status_code == 401
        password = await client.post("/auth/login", json=login)
        assert password.status_code == 200
        await change(is_active=False)
        assert (await exchange()).status_code == 401
        assert (await client.get("/admin/tenants", headers=headers)).status_code == 401
        await change(is_active=True, role="admin")
        assert (await exchange()).status_code == 401
        await change(role="superadmin", access_key_hash=_key_digest(key + "changed"))
        assert (await exchange()).status_code == 401
        assert (await client.get("/admin/tenants", headers=headers)).status_code == 401
        await configure(email, None)
        assert (await client.get("/admin/tenants", headers=headers)).status_code == 401
        original = {"Authorization": "Bearer " + password.json()["access_token"]}
        assert (await client.get("/admin/tenants", headers=original)).status_code == 200
    finally:
        async with AsyncSessionLocal.begin() as db:
            await db.execute(delete(User).where(User.id == uid))
