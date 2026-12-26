"""Use a disposable schema in one rolled-back PostgreSQL transaction."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from sentinel.api.routes.desk_metrics import router
from sentinel.core.auth import TenantContext, get_current_tenant
from sentinel.db.base import Base, get_db
from sentinel.db.models.camera import CameraRecord
from sentinel.db.models.desk_metrics import DeskCheck
from sentinel.db.models.tenant import Tenant
from sentinel.services.analytics import desk_metrics as metrics

PATH = "/api/v1/analytics/desk-checks"
BASE_TIME = datetime.now(ZoneInfo("Europe/Moscow")).replace(
    minute=0, second=0, microsecond=0,
) - timedelta(hours=25)


@pytest.fixture
async def pilot(monkeypatch):
    url = os.getenv("EDGE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set EDGE_TEST_DATABASE_URL to a disposable database")
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            schema = "test_desk_" + uuid4().hex
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(Base.metadata.create_all)
            sessions = async_sessionmaker(conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
            monkeypatch.setattr(metrics, "AsyncSessionLocal", sessions)
            async with sessions.begin() as db:
                for sid in ("a", "b"):
                    db.add(Tenant(id=sid, name=sid, slug=sid))
                await db.flush()
                for cid in ("a1", "a2", "b1"):
                    db.add(CameraRecord(id=cid, tenant_id=cid[0], url="demo"))

            async def get_test_db():
                async with sessions() as db:
                    yield db

            ctx = TenantContext("a", "admin")
            app = FastAPI()
            app.include_router(router, prefix="/api/v1")
            app.dependency_overrides[get_current_tenant] = lambda: ctx
            app.dependency_overrides[get_db] = get_test_db
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                yield SimpleNamespace(client=client, ctx=ctx, sessions=sessions)
        finally:
            await transaction.rollback()
    await engine.dispose()


async def record(camera, second, state, gap=False, veto=False, tenant=None):
    ms = round((BASE_TIME + timedelta(seconds=second)).timestamp() * 1000)
    await metrics.record_check(tenant or camera[0], camera, ms, state, gap, veto)
    await asyncio.gather(*metrics._pending)


async def test_observations_scoped_to_camera_and_half_open_local_time(pilot):
    await record("a1", 0, "occupied")
    await record("a1", 0, "confirmed")  # retry cannot rewrite a check
    await record("a2", 0, "uncertain", veto=True)
    await record("a1", 5, "paused")
    await record("a1", 10, "counting", gap=True)
    await record("a1", 15, "confirmed")
    await record("a1", 20, "confirmed")
    await record("b1", 5, "occupied")
    await record("b1", 10, "occupied", tenant="a")
    start = BASE_TIME.replace(tzinfo=None)
    params = {"start": start.isoformat(), "end": (start + timedelta(seconds=20)).isoformat()}
    response = await pilot.client.get(PATH, params=params)
    assert response.status_code == 200
    data = response.json()
    assert datetime.fromisoformat(data.pop("first_at")) == BASE_TIME
    assert datetime.fromisoformat(data.pop("last_at")) == BASE_TIME + timedelta(seconds=15)
    assert data == {"frames": 4, "occupied": 1, "uncertain": 1, "not_seen": 2, "pauses": 1, "vetoes": 1}
    assert (await pilot.client.get(PATH, params={**params, "tenant_id": "b"})).status_code == 403
    pilot.ctx.role = "superadmin"
    for query in ({}, {"tenant_id": "__all__"}):
        assert (await pilot.client.get(PATH, params=query)).status_code == 422
    assert (await pilot.client.get(PATH, params={"tenant_id": "missing"})).status_code == 404
    assert (await pilot.client.get(PATH, params={**params, "tenant_id": "b"})).json()["frames"] == 1


async def test_expired_data_hidden_before_purge_and_recent_data_survives(pilot):
    old = datetime.now(UTC) - timedelta(days=15)
    async with pilot.sessions.begin() as db:
        db.add(DeskCheck(
            tenant_id="a", camera_id="a1", checked_at=old, state="occupied", gap=False, veto=False,
        ))
    await record("a1", 0, "counting")
    params = {"start": (old - timedelta(hours=1)).isoformat(), "end": (old + timedelta(hours=1)).isoformat()}
    result = (await pilot.client.get(PATH, params=params)).json()
    assert result["frames"] == 0 and result["first_at"] is None and result["last_at"] is None
    assert (await pilot.client.get(PATH, params={"start": old.isoformat()})).status_code == 422
    await metrics.purge_old_checks()
    async with pilot.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(DeskCheck)) == 1
        assert await db.scalar(select(DeskCheck.checked_at)) == BASE_TIME


async def test_database_error_does_not_interrupt_pipeline(monkeypatch):
    def broken():
        raise RuntimeError("no connection")

    monkeypatch.setattr(metrics, "AsyncSessionLocal", SimpleNamespace(begin=broken))
    await record("a1", 0, "occupied")
    assert not metrics._pending
