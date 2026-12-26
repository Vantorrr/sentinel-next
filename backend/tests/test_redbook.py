"""Incidents, evidence and reporting. Optional DB tests use only a disposable PostgreSQL."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from sentinel.api.routes.analytics import router
from sentinel.core.auth import TenantContext, get_current_tenant
from sentinel.core.events import EventBus, EventType, SentinelEvent
from sentinel.db.base import get_db
from sentinel.db.models.camera import CameraRecord
from sentinel.db.models.person import Alert
from sentinel.db.models.tenant import Tenant, default_schedule
from sentinel.services import push
from sentinel.services.ai.zone_tracker import EMPTY_CODE, DeskTiming, ZoneConfig, ZoneTracker
from sentinel.services.analytics import incidents, rules
from sentinel.services.analytics.evidence import attach_photo, evidence_cutoff, purge_expired_files
from sentinel.services.analytics.rules import RuleChange, Schedule, is_open

JPEG = b"\xff\xd8\xffframe\xff\xd9"
CODE = "RB-CH3-UNATTENDED"
ALL_DAY = {str(day): [["00:00", "24:00"]] for day in range(7)}
TEST_URL = os.getenv("EDGE_TEST_DATABASE_URL")


def test_local_schedule_and_manual_closure():
    salon = Tenant(timezone="Europe/Moscow", schedule=default_schedule(), is_active=True)
    salon.schedule["0"] = [["10:00", "13:00"], ["14:00", "22:00"]]
    salon.schedule["1"] = []
    monday = datetime(2026, 12, 21, tzinfo=UTC)
    for hour, expected in [(6, False), (7, True), (10, False), (11, True), (19, False), (32, False)]:
        assert is_open(salon, monday + timedelta(hours=hour)) is expected
    salon.closed = True
    assert not is_open(salon, monday.replace(hour=13))


@pytest.mark.parametrize("invalid", [
    [["10:00", "10:00"]], [["09:00", "13:00"], ["12:00", "20:00"]],
    [["23:00", "01:00"]], [["24:00", "24:01"]], [["08:15", "25:00"]],
])
def test_bad_hours(invalid):
    with pytest.raises(ValidationError):
        Schedule(timezone="Europe/Moscow", schedule={**ALL_DAY, "1": invalid}, closed=False)


def test_invalid_timezone_and_thresholds():
    with pytest.raises(ValidationError):
        Schedule(timezone="Invalid/Time", schedule=ALL_DAY, closed=False)
    for params in ({"max_wait_seconds": 0}, {"score_penalty": 999}, {"max_absence_seconds": 999999}):
        with pytest.raises(ValidationError):
            RuleChange(enabled=True, params_json=params)


async def test_photo_retention_and_fixed_key(tmp_path, monkeypatch):
    monkeypatch.setattr(incidents.cfg, "EVIDENCE_DIR", str(tmp_path))
    row = Alert(id=91, created_at=datetime.now(UTC))
    await attach_photo(row, b"hike")
    assert row.snapshot_url is None
    await attach_photo(row, JPEG)
    assert row.snapshot_url == "/api/v1/analytics/alerts/91/snapshot"
    assert await incidents.read_photo(row) == JPEG
    path = tmp_path / f"{row.snapshot_key}.jpg"
    assert path.stat().st_mode & 0o077 == 0
    row.created_at = evidence_cutoff() - timedelta(seconds=1)
    assert await incidents.read_photo(row) is None
    os.utime(path, (row.created_at.timestamp(),) * 2)
    unrelated = tmp_path / "unrelated.jpg"
    unrelated.write_bytes(JPEG)
    os.utime(unrelated, (row.created_at.timestamp(),) * 2)
    purge_expired_files(evidence_cutoff())
    assert unrelated.exists() and not path.exists()
    row.snapshot_key = "../elsewhere"
    row.created_at = datetime.now(UTC)
    assert await incidents.read_photo(row) is None


async def test_debounce_across_replicas(monkeypatch):
    client = AsyncMock()
    client.set.side_effect = [True, None, TimeoutError()]
    monkeypatch.setattr(EventBus.get(), "_pub", client)
    assert await incidents._claim("k", 3)
    client.set.assert_awaited_with("sentinel:cooldown:k", "1", nx=True, ex=3)
    assert not await incidents._claim("k", 3)
    assert await incidents._claim("k", 3)  # Fall back to the SQL lock on Redis failure.


@pytest.fixture
async def pilot(tmp_path, monkeypatch):
    if not TEST_URL:
        pytest.skip("Set EDGE_TEST_DATABASE_URL to an isolated migrated PostgreSQL")
    engine = create_async_engine(TEST_URL)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    salon, other, camera = (str(uuid4()) for _ in range(3))
    principal = TenantContext(salon, "admin", str(uuid4()))
    monkeypatch.setattr(incidents.cfg, "EVIDENCE_DIR", str(tmp_path))
    monkeypatch.setattr(incidents.cfg, "VLM_ENABLED", False)
    monkeypatch.setattr(incidents, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(rules, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(incidents, "_queue", AsyncMock())
    monkeypatch.setattr(push, "deliver", AsyncMock())
    monkeypatch.setattr(EventBus.get(), "_pub", None)
    monkeypatch.setattr(EventBus.get(), "publish", AsyncMock())

    async def db():
        async with sessions() as session:
            yield session

    def event(**overrides):
        args = {
            "camera_id": camera, "tenant_id": salon, "type": EventType.CLIENT_UNATTENDED,
            "payload": {"zone_id": "door", "zone_type": "entrance", "zone_name": "Вход"},
        }
        return SentinelEvent(**{**args, **overrides})

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_tenant] = lambda: principal
    try:
        async with sessions() as session, session.begin():
            for sid in (salon, other):
                session.add(Tenant(id=sid, name=sid, slug=sid, schedule=ALL_DAY))
            await session.flush()
            session.add(CameraRecord(id=camera, tenant_id=salon, url="demo"))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield SimpleNamespace(
                client=client, principal=principal, salon=salon, other=other,
                sessions=sessions, event=event, camera=camera,
            )
    finally:
        async with sessions() as session, session.begin():
            await session.execute(delete(Tenant).where(Tenant.id.in_([salon, other])))
        await engine.dispose()


BASE = "/api/v1/analytics"
BOOK = BASE + "/redbook"
ALERTS = BASE + "/alerts"


def desk_event(pilot, start_ms, elapsed, measured):
    return pilot.event(
        type=EventType.STAFF_ABSENT, timestamp_ms=start_ms + elapsed * 1000,
        payload={"zone_id": "desk", "zone_type": "reception", "zone_name": "Стойка",
                 "absence_started_ms": start_ms, "absence_seconds": measured},
    )


async def test_observed_absence_includes_pre_alert_and_excludes_gaps_through_recovery(pilot):
    start = int(datetime.now(UTC).timestamp() * 1000) - 235_000
    await incidents.handle_detection(desk_event(pilot, start, 190, 180), JPEG)
    row, = (await pilot.client.get(ALERTS, params={"start": "2020-01-01"})).json()
    assert row["absence_seconds"] == 180
    assert datetime.fromisoformat(row["absence_started_at"]) == datetime.fromtimestamp(start/1000, UTC)
    assert datetime.fromisoformat(row["created_at"]) == datetime.fromtimestamp(start/1000+190, UTC)
    item = f"{ALERTS}/{row['id']}"
    await pilot.client.patch(item, json={"status": "acknowledged"})
    incidents._queue.reset_mock()
    await incidents.handle_detection(desk_event(pilot, start, 215, 195))
    incidents._queue.assert_awaited_once()
    # A decreasing timer or another reader's series cannot overwrite the measurement.
    await incidents.handle_detection(desk_event(pilot, start, 220, 190))
    await incidents.handle_detection(desk_event(pilot, start+2000, 220, 200))
    assert (await pilot.client.get(item)).json()["absence_seconds"] == 195
    final = DeskTiming(start, start + 225000, 205000)
    await incidents.end_detection(pilot.salon, pilot.camera, "desk", EMPTY_CODE, final=final)
    ended = (await pilot.client.get(item)).json()
    assert ended["status"] == "acknowledged" and ended["ended_at"]
    assert ended["absence_seconds"] == 205 and ended["snapshot_url"] == row["snapshot_url"]
    assert datetime.fromisoformat(ended["last_seen_at"]) == datetime.fromtimestamp(start/1000+225, UTC)
    push.deliver.assert_awaited_once()
    EventBus.get().publish.assert_awaited_once()


@pytest.mark.parametrize("cleanup", [True, False])
async def test_expired_desk_episode_queues_a_final_edit_at_last_measurement(pilot, cleanup):
    start = int(datetime.now(UTC).timestamp() * 1000) - 490_000
    await incidents.handle_detection(desk_event(pilot, start, 210, 192))
    incidents._queue.reset_mock()
    if cleanup:
        await incidents.cleanup_once()
    else:
        await incidents.handle_detection(desk_event(pilot, start+300000, 180, 180))
    expired = incidents._queue.await_args_list[0].args[1]
    assert expired.ended_at == expired.last_seen_at and expired.active_key is None
    assert expired.absence_seconds == 192
    assert incidents._queue.await_count == (1 if cleanup else 2)


@pytest.mark.parametrize("cleanup", [True, False])
@pytest.mark.parametrize("decision", ["new", "acknowledged", "disputed", "false_positive", "resolved"])
async def test_same_desk_clock_survives_silence_without_a_second_alert(pilot, monkeypatch, cleanup, decision):
    # 75 s between confirmations, with only 40 s of observed absence in that gap.
    start = int(datetime.now(UTC).timestamp() * 1000) - 260_000
    verify = AsyncMock(return_value={"status": "confirmed"})
    monkeypatch.setattr(incidents.cfg, "VLM_ENABLED", True)
    monkeypatch.setattr(incidents, "_verify", verify)
    await incidents.handle_detection(desk_event(pilot, start, 180, 180), JPEG)
    row, = (await pilot.client.get(ALERTS, params={"start": "2020-01-01"})).json()
    item = f"{ALERTS}/{row['id']}"
    if decision != "new":
        result = await pilot.client.patch(item, json={"status": decision, "resolution_note": "Сверено"})
        assert result.status_code == 200
    if cleanup:
        await incidents.cleanup_once()
    incidents._queue.reset_mock()
    await incidents.handle_detection(desk_event(pilot, start, 255, 220), JPEG.replace(b"frame", b"second"))
    current, = (await pilot.client.get(ALERTS, params={"start": "2020-01-01"})).json()
    assert current["id"] == row["id"] and current["status"] == decision
    assert (await pilot.client.get(current["snapshot_url"])).content == JPEG
    if decision != "new":
        assert current["resolution_note"] == "Сверено"
    if decision in {"resolved", "false_positive"}:
        assert current["absence_seconds"] == 180
        incidents._queue.assert_not_awaited()
    else:
        assert current["absence_seconds"] == 220 and current["ended_at"] is None
        if decision == "disputed":
            incidents._queue.assert_not_awaited()
        else:
            incidents._queue.assert_awaited_once()
    verify.assert_awaited_once()
    push.deliver.assert_not_awaited()  # Original observation was already stale in this replay.
    EventBus.get().publish.assert_not_awaited()


@pytest.mark.parametrize("cleanup", [False, True])
async def test_explicit_desk_end_rejects_late_continuations_but_accepts_new_timer(pilot, cleanup):
    start = int(datetime.now(UTC).timestamp() * 1000) - 490_000
    await incidents.handle_detection(desk_event(pilot, start, 180, 180), JPEG)
    if cleanup:
        await incidents.cleanup_once()
    final = DeskTiming(start, start + 185000, 185000)
    await incidents.end_detection(pilot.salon, pilot.camera, "desk", EMPTY_CODE, final=final)
    await incidents.handle_detection(desk_event(pilot, start, 450, 320), JPEG)
    old, = (await pilot.client.get(ALERTS, params={"start": "2020-01-01"})).json()
    assert old["ended_at"] and old["absence_seconds"] == 185
    await incidents.handle_detection(desk_event(pilot, start + 300000, 180, 180), JPEG)
    new, original = (await pilot.client.get(ALERTS, params={"start": "2020-01-01"})).json()
    assert new["id"] != old["id"] and original == old
    assert new["ended_at"] is None and new["absence_seconds"] == 180


async def test_live_desk_reconfirmation_after_repeated_frame_gaps_keeps_one_card(pilot, monkeypatch):
    start = int(datetime.now(UTC).timestamp() * 1000) - 255_000
    zone = ZoneConfig("desk", "Стойка", "reception", [(0, 0), (0, 1), (1, 1)], staff_required=True)
    tracker = ZoneTracker(pilot.camera, "salon", pilot.salon, [zone], poll_interval_sec=5)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(start / 1000 + second, tz)

    monkeypatch.setattr(incidents, "datetime", Clock)
    for second in range(0, 256, 5):
        if second == 245:
            await incidents.cleanup_once()
        for event in tracker.update(
            [], {}, timestamp_ms=start + second * 1000, snapshot_gap=second in range(185, 246, 10),
        ):
            await incidents.handle_detection(event, JPEG)
    row, = (await pilot.client.get(ALERTS, params={"start": "2020-01-01"})).json()
    assert row["absence_seconds"] == 220 and row["ended_at"] is None
    assert {call.args[1].id for call in incidents._queue.await_args_list} == {row["id"]}
    push.deliver.assert_awaited_once()
    EventBus.get().publish.assert_awaited_once()


async def test_legacy_and_invalid_durations_are_unknown(pilot):
    start = int(datetime.now(UTC).timestamp() * 1000) - 200000
    await incidents.handle_detection(desk_event(pilot, start, 190, 999))
    row, = (await pilot.client.get(ALERTS, params={"start": "2020-01-01"})).json()
    assert row["absence_seconds"] is None and row["absence_started_at"] is None


async def test_incident_lifecycle_photo_isolation_and_score(pilot):
    c = pilot.client
    first = pilot.event(timestamp_ms=int((datetime.now(UTC).timestamp() - 10) * 1000))
    await asyncio.gather(*(incidents.handle_detection(first, JPEG) for _ in range(3)))
    await incidents.handle_bus_alert(EventBus.get().publish.await_args.args[0])
    await incidents.handle_detection(pilot.event(), JPEG)
    push.deliver.assert_awaited_once()
    EventBus.get().publish.assert_awaited_once()
    rows = (await c.get(ALERTS)).json()
    assert len(rows) == 1
    row = rows[0]
    assert row["remark_code"] == CODE and row["severity"] == "critical"
    assert row["last_seen_at"] != row["created_at"]
    assert "snapshot_key" not in row
    item = f"{ALERTS}/{row['id']}"
    image = await c.get(row["snapshot_url"])
    assert image.content == JPEG and "no-store" in image.headers["cache-control"]
    stats = (await c.get(BOOK + "/remarks")).json()
    assert stats["score"] == 85 and stats["precision"][CODE] is None
    assert (await c.get(BOOK + "/ranking")).status_code == 403
    pilot.principal.tenant_id = pilot.other
    assert (await c.get(row["snapshot_url"])).status_code == 404
    assert (await c.patch(item, json={"status": "resolved"})).status_code == 404
    assert (await c.get(ALERTS, params={"tenant_id": pilot.salon})).status_code == 403
    pilot.principal.tenant_id = pilot.salon
    pilot.principal.role = "viewer"
    assert (await c.patch(item, json={"status": "resolved"})).status_code == 403
    pilot.principal.role = "admin"
    ack = (await c.patch(item, json={"status": "acknowledged"})).json()
    assert ack["acknowledged_by"] == pilot.principal.user_id
    note = {"status": "false_positive", "resolution_note": "Гость с сотрудником"}
    final = (await c.patch(item, json=note)).json()
    assert final["resolution_note"] == note["resolution_note"]
    assert len((await c.get(item)).json()["history"]) == 2
    assert (await c.patch(item, json={"status": "resolved"})).status_code == 409
    stats = (await c.get(BOOK + "/remarks")).json()
    assert stats["score"] == 100 and stats["total"] == 0 and stats["precision"][CODE] == 0
    await incidents.handle_detection(pilot.event(), JPEG)
    assert len((await c.get(ALERTS)).json()) == 1
    await incidents.end_detection(pilot.salon, pilot.camera, "door", CODE)
    await incidents.handle_detection(pilot.event(), JPEG)
    assert len((await c.get(ALERTS)).json()) == 2
    pilot.principal.role = "superadmin"
    ranking = (await c.get(BOOK + "/ranking")).json()
    assert next(t for t in ranking if t["tenant_id"] == pilot.salon)["score"] == 85


async def test_salon_rules_camera_override_and_breaks(pilot):
    c = pilot.client
    path = BOOK + "/rules/" + CODE
    salon = {"enabled": False, "params_json": {"max_wait_seconds": 20}}
    assert (await c.put(path, json=salon)).status_code == 200
    await incidents.handle_detection(pilot.event(), JPEG)
    assert (await c.get(ALERTS)).json() == []
    params = {"camera_id": pilot.camera}
    result = (await c.put(path, params=params, json={"enabled": True})).json()
    assert result["enabled"] and result["params_json"] == salon["params_json"]
    assert (await rules.load_policy(pilot.salon, pilot.camera))["rules"][CODE]["enabled"]
    closed = {"closed": True, "schedule": ALL_DAY, "timezone": "Europe/Moscow"}
    assert (await c.put(BOOK + "/schedule", json=closed)).json() == closed
    await incidents.handle_detection(pilot.event(), JPEG)
    assert (await c.get(ALERTS)).json() == []
    pilot.principal.tenant_id = pilot.other
    assert (await c.put(path, params=params, json=salon)).status_code == 404
    pilot.principal.tenant_id = pilot.salon
    assert (await c.delete(path, params=params)).status_code == 204
    rules_list = (await c.get(BOOK + "/rules", params=params)).json()
    assert not next(r for r in rules_list if r["code"] == CODE)["enabled"]


async def test_vlm_dispute_and_confirmed_visual_trigger(pilot, monkeypatch):
    monkeypatch.setattr(incidents.cfg, "VLM_ENABLED", True)
    verify = AsyncMock(return_value={"status": "uncertain", "reason": "Ракурс"})
    monkeypatch.setattr(incidents, "_verify", verify)
    await incidents.handle_detection(pilot.event(), JPEG)
    await incidents.handle_detection(pilot.event(), JPEG)
    verify.assert_awaited_once()
    incidents._queue.assert_not_awaited()
    push.deliver.assert_not_awaited()
    assert (await pilot.client.get(ALERTS)).json()[0]["status"] == "disputed"
    assert (await pilot.client.get(BOOK + "/remarks")).json()["score"] == 100
    verify.return_value = {"status": "confirmed", "remark_code": "RB-CH3-PHONE"}
    await incidents.guest_arrival(pilot.event(type=EventType.ZONE_ENTERED), JPEG)
    assert len((await pilot.client.get(ALERTS)).json()) == 1
    await pilot.client.put(BOOK + "/rules/RB-CH3-PHONE", json={"enabled": True})
    await incidents.guest_arrival(pilot.event(type=EventType.ZONE_ENTERED), JPEG)
    rows = (await pilot.client.get(ALERTS)).json()
    assert rows[0]["remark_code"] == "RB-CH3-PHONE" and rows[0]["score_penalty"] == 0


async def test_full_period_not_truncated_by_feed(pilot):
    async with pilot.sessions() as session, session.begin():
        for i in range(125):
            session.add(Alert(
                tenant_id=pilot.salon, type="client.unattended", severity="critical",
                camera_id=pilot.camera, location_id="reception", description="Гость",
                chapter="3", remark_code=CODE, score_penalty=15, acknowledged=True,
                created_at=datetime.now(UTC) - timedelta(seconds=10), acknowledged_at=datetime.now(UTC),
                status="resolved" if i < 100 else "false_positive",
            ))
    result = (await pilot.client.get(BOOK + "/remarks", params={"start": "2020-01-01"})).json()
    assert result["score"] == 0 and result["total"] == 100
    assert result["precision"][CODE] == 0.8
    assert result["avg_response_seconds"] == 10.0 and result["chapters"] == {"3": 100}
    async with pilot.sessions() as session:
        assert await session.scalar(select(Alert.id).where(Alert.tenant_id == pilot.salon))


async def test_reused_tracks_and_forged_ids_do_not_link_customers(pilot):
    from sentinel.db.models.person import Person, Visit
    from sentinel.db.queries.analytics import get_visits
    from sentinel.services.analytics.db_writer import DBWriter

    writer = DBWriter()
    identifier = str(uuid4())
    async with pilot.sessions() as db, db.begin():
        person = Person(id=identifier, tenant_id=pilot.other, name="Private")
        db.add(person)
        await db.flush()
        own = pilot.event(person_id=identifier, track_id="1")
        other = pilot.event(tenant_id=pilot.other, track_id="1")
        await writer._on_entered(db, own)
        await writer._on_entered(db, other)
        await writer._on_identified(db, own)
        assert person.visit_count == 0
        await writer._on_lost(db, own)
        ours = await db.scalar(select(Visit).where(Visit.tenant_id == pilot.salon))
        theirs = await db.scalar(select(Visit).where(Visit.tenant_id == pilot.other))
        assert not ours.person_id and ours.left_at
        assert not theirs.left_at
        # Simulate a bad historical row. The JOIN must not expose the foreign name.
        ours.person_id = identifier
        rows = await get_visits(db, pilot.salon, "2020-01-01", "2100-01-01")
        assert rows[0]["person"]["name"] == "Unknown"
        ours.person_id = None


async def test_incident_and_telegram_outbox_share_commit(pilot, monkeypatch):
    from sentinel.db.models.notifications import NotificationLog, NotificationTarget
    from sentinel.services.notifications import outbox

    monkeypatch.setattr(outbox.cfg, "TELEGRAM_BOT_TOKEN", "test-local-only")

    async def enqueue(db, alert):
        await db.flush()
        await outbox.queue_incident(db, alert)

    monkeypatch.setattr(incidents, "_queue", enqueue)
    async with pilot.sessions() as db, db.begin():
        for sid in (pilot.salon, pilot.other):
            db.add(NotificationTarget(tenant_id=sid, chat_id=sid, role="admin", label="Тест"))
    await incidents.handle_detection(pilot.event(), JPEG)
    await incidents.handle_detection(pilot.event(), JPEG)
    async with pilot.sessions() as db:
        alert = await db.scalar(select(Alert).where(Alert.tenant_id == pilot.salon))
        jobs = (await db.scalars(select(NotificationLog).where(NotificationLog.alert_id == alert.id))).all()
        assert len(jobs) == 1 and jobs[0].tenant_id == pilot.salon
        assert await incidents.read_photo(alert) == JPEG


async def test_catalog_references_and_waiting_exception(pilot):
    catalog = (await pilot.client.get(BOOK + "/rules")).json()
    assert len(catalog) == 8
    assert all(row["source_ref"] for row in catalog)
    reception = next(r for r in catalog if r["code"] == "RB-CH11-RECEPTION-EMPTY")
    assert "17.3" in reception["source_ref"] and "мастер" in reception["action_hint"]
    await incidents.handle_detection(
        pilot.event(payload={"zone_id": "tea", "zone_type": "waiting"}), JPEG,
    )
    row = (await pilot.client.get(ALERTS)).json()[0]
    assert row["status"] == "disputed" and "3.1" in row["source_ref"]
    push.deliver.assert_not_awaited()
    incidents._queue.assert_not_awaited()
    stats = (await pilot.client.get(BOOK + "/remarks")).json()
    assert stats["score"] == 100 and stats["total"] == 0 and stats["pending_review"] == 1
    pilot.principal.tenant_id = pilot.other
    assert (await pilot.client.get(BOOK + "/remarks")).json()["pending_review"] == 0
    pilot.principal.tenant_id = pilot.salon
    response = await pilot.client.patch(
        f"{ALERTS}/{row['id']}", json={"status": "false_positive", "resolution_note": "Проверено"},
    )
    assert response.status_code == 200
    stats = (await pilot.client.get(BOOK + "/remarks")).json()
    assert stats["pending_review"] == 0 and stats["score"] == 100
