"""Admin API tests."""

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_admin_stats(client: AsyncClient, auth_headers: dict):
    resp = await client.get("/admin/stats", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "total_tenants" in data
    assert "total_users" in data


@pytest.mark.asyncio
async def test_admin_list_tenants(client: AsyncClient, auth_headers: dict):
    resp = await client.get("/admin/tenants", headers=auth_headers)
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


@pytest.mark.asyncio
async def test_admin_create_and_delete_tenant(client: AsyncClient, auth_headers: dict):
    import uuid
    slug = f"test-{uuid.uuid4().hex[:8]}"

    create_resp = await client.post("/admin/tenants", headers=auth_headers, json={
        "name": "Test Salon",
        "slug": slug,
        "plan": "free",
        "max_cameras": 2,
    })
    assert create_resp.status_code == 201
    tenant_id = create_resp.json()["id"]
    assert create_resp.json()["api_key"].startswith("sk-")

    del_resp = await client.delete(f"/admin/tenants/{tenant_id}", headers=auth_headers)
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] == tenant_id


@pytest.mark.asyncio
async def test_admin_requires_auth(client: AsyncClient):
    resp = await client.get("/admin/stats")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_salon_directory_tracks_live_bindings_and_separate_access(client, auth_headers):
    from uuid import uuid4

    from sqlalchemy import delete

    from sentinel.db.base import AsyncSessionLocal
    from sentinel.db.models.camera import CameraRecord
    from sentinel.db.models.notifications import NotificationLog, NotificationTarget
    from sentinel.db.models.tenant import Tenant
    from sentinel.db.models.zone import Zone

    suffix = uuid4().hex[:12]
    body = {"name": "Салон", "slug": f"point-{suffix}", "hours": {
        "timezone": "Asia/Novosibirsk", "closed": True,
        "schedule": {str(n): [["09:00", "20:00"]] for n in range(7)},
    }}
    endpoint = "/admin/tenants"
    create = await client.post(endpoint, headers=auth_headers, json=body)
    assert create.status_code == 201
    tid = create.json()["id"]

    async def current():
        r = await client.get(endpoint, headers=auth_headers)
        assert r.status_code == 200
        row = next(item for item in r.json() if item["id"] == tid)
        assert "chat_id" not in row and "api_key" not in row
        return row

    try:
        assert (await client.post(endpoint, headers=auth_headers, json=body)).status_code == 400
        first = await current()
        assert first["timezone"] == "Asia/Novosibirsk" and first["closed"] and not first["working_now"]
        assert first["personal_keys"] == first["confirmed_chats"] == 0
        key = await client.post(f"{endpoint}/{tid}/access-keys", headers=auth_headers,
                                json={"name": "Получатель", "telegram_role": "owner"})
        assert key.status_code == 201
        async with AsyncSessionLocal.begin() as db:
            db.add_all([CameraRecord(id=suffix + s, tenant_id=tid, url="local") for s in ["a", "b"]])
            for s, kind in [("a", "reception"), ("a", "entrance"), ("b", "staff_desk")]:
                db.add(Zone(id=str(uuid4()), camera_id=suffix + s, tenant_id=tid, name=kind,
                            zone_type=kind, staff_required=kind == "reception", polygon="[[0,0],[1,1],[0,2]]"))
            target = NotificationTarget(tenant_id=tid, chat_id=suffix, label="test", role="admin")
            db.add(target)
            await db.flush()
            target_id = target.id
        second = await current()
        assert second["owner_keys"] == second["shift_chats"] == 1
        assert second["confirmed_chats"] == 0 and not second["reception_camera_ids"]
        assert second["entrance_camera_ids"] == [suffix + "a"]
        async with AsyncSessionLocal.begin() as db:
            db.add(Zone(id=str(uuid4()), camera_id=suffix + "a", tenant_id=tid, name="Стойка",
                        zone_type="staff_desk", polygon="[[0,0],[1,1],[0,2]]"))
            db.add(NotificationLog(tenant_id=tid, target_id=target_id, kind="test",
                                   dedupe_key=suffix, status="sent", message_id=1))
        ready = await current()
        assert ready["confirmed_chats"] == 1 and ready["reception_camera_ids"] == [suffix + "a"]
    finally:
        async with AsyncSessionLocal.begin() as db:
            await db.execute(delete(Tenant).where(Tenant.id == tid))
