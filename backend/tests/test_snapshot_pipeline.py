"""JPEG polling and Red Book timers. The real Hik-Connect account is never contacted."""

from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import cv2
import numpy as np
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from sentinel.api.routes import cameras, hikconnect, zones
from sentinel.core.auth import TenantContext, get_current_tenant
from sentinel.core.events import EventType
from sentinel.db.base import get_db
from sentinel.db.models.camera import CameraRecord
from sentinel.db.models.tenant import Tenant
from sentinel.pipeline import camera
from sentinel.pipeline.camera import CameraConfig, CameraFrame, CameraReader
from sentinel.pipeline.manager import PipelineManager
from sentinel.pipeline.processor import CameraProcessor
from sentinel.services.ai.zone_tracker import EMPTY_CODE, GUEST_CODE, ZoneConfig, ZoneTracker
from sentinel.services.analytics import incidents, rules
from sentinel.services.hikconnect.openapi import (
    HikOpenApiEncryptedError,
    HikOpenApiError,
    HikOpenApiTimeoutError,
    HikOpenCamera,
    HikOpenDevice,
    RequestBudget,
)

IMAGE = np.full((120, 160, 3), 64, dtype=np.uint8)
JPEG = cv2.imencode(".jpg", IMAGE)[1].tobytes()
POLYGON = [(0, 0), (160, 0), (160, 120), (0, 120)]
DESK = ZoneConfig("desk", "Стойка", "staff_desk", [(0, 0), (30, 0), (30, 100), (0, 100)])
GUEST = ZoneConfig("door", "Вход", "entrance", POLYGON, max_wait_seconds=10)
EMPTY = ZoneConfig("rec", "Стойка", "reception", POLYGON, staff_required=True,
                   max_absence_seconds=10)
POLICY = {"open": True, "rules": {
    GUEST_CODE: {"enabled": True, "params_json": {}},
    EMPTY_CODE: {"enabled": True, "params_json": {}},
}}


def _person(identity: str, x=100):
    return SimpleNamespace(track_id=identity, cx=x, cy=55, bbox=[x-6, 12, x+6, 98])


def _config():
    return CameraConfig(id="hc-test", tenant_id="salon", url="", source_type="hikconnect_openapi",
                        hik_serial="TEST", hik_channel=1, poll_interval_sec=5)


def _observe(tracker, second, people, roles=None, policy=POLICY):
    return [e for e in tracker.update(
        people, roles or {}, timestamp_ms=second * 1000, policy=policy, frame_width=160,
    ) if e.type in {EventType.CLIENT_UNATTENDED, EventType.STAFF_ABSENT}]


def test_anonymous_observations_do_not_require_a_stable_track_id():
    tracker = ZoneTracker("cam", "door", "tenant", [GUEST], poll_interval_sec=5)
    assert not _observe(tracker, 0, [_person("a")])
    assert not _observe(tracker, 5, [_person("b")])
    assert len(tracker.arrivals) == 1
    assert not _observe(tracker, 5, [_person("b")])  # replay
    event, = _observe(tracker, 10, [_person("c")])
    assert event.payload["samples"] == 3 and event.payload["remark_code"] == GUEST_CODE
    assert not event.track_id and event.timestamp_ms == 10_000
    assert not _observe(tracker, 15, [_person("d")])
    assert not _observe(tracker, 20, [])
    assert not tracker.ended
    assert not _observe(tracker, 25, [])
    assert tracker.ended == [("door", GUEST_CODE)]


def test_wait_restored_by_staff_or_different_person_needs_full_new_interval():
    tracker = ZoneTracker("cam", "door", "tenant", [GUEST, DESK], poll_interval_sec=5)
    assert not _observe(tracker, 0, [_person("a")])
    assert not _observe(tracker, 5, [_person("b")])
    assert not _observe(tracker, 10, [_person("guest", 34), _person("staff", 25)])
    assert not _observe(tracker, 15, [_person("new", 36)])
    assert not _observe(tracker, 20, [_person("new", 36)])
    assert not _observe(tracker, 25, [_person("other", 100)])  # no transfer across door
    assert not _observe(tracker, 30, [_person("last", 100)])
    assert _observe(tracker, 35, [_person("other-id", 110)])


def test_absence_protected_by_desk_face_and_uncertainty():
    tracker = ZoneTracker("cam", "desk", "tenant", [EMPTY, DESK], poll_interval_sec=5)
    for sec in range(0, 30, 5):
        assert not _observe(tracker, sec, [_person("desk", 20)])
    for sec in range(30, 50, 5):
        assert not _observe(tracker, sec, [_person("known")], {"known": {"category": "staff"}})
    assert not _observe(tracker, 50, [])
    assert not _observe(tracker, 55, [])
    event, = _observe(tracker, 60, [])
    assert event.payload["remark_code"] == EMPTY_CODE
    tracker.reload_zones([EMPTY])
    for sec in range(70, 180, 5):
        assert not _observe(tracker, sec, [_person("unknown")])


def test_disabled_and_closed_rules_and_silent_gaps_reset_the_clock():
    tracker = ZoneTracker("cam", "desk", "tenant", [EMPTY], poll_interval_sec=5)
    closed = {"open": False, "rules": {}}
    disabled = {"open": True, "rules": {EMPTY_CODE: {"enabled": False}}}
    longer = {"open": True, "rules": {
        EMPTY_CODE: {"enabled": True, "params_json": {"max_absence_seconds": 25}},
    }}
    for second, policy in [(0, POLICY), (5, POLICY), (10, closed), (15, POLICY), (20, POLICY),
                           (25, disabled), (30, POLICY), (35, POLICY), (180, POLICY), (185, POLICY),
                           (190, longer), (195, longer), (200, longer)]:
        assert not _observe(tracker, second, [], policy=policy)
    assert _observe(tracker, 205, [], policy=longer)


async def test_quota_fifo_replicas_and_redis_outage():
    shared = AsyncMock()
    shared.set.return_value = True
    budget = RequestBudget(shared, "a")
    order = []

    async def stream(index):
        for _ in range(2):
            await budget.acquire()
            order.append((index, time.monotonic()))
            await asyncio.sleep(0)

    await asyncio.gather(*(stream(i) for i in range(3)))
    assert [index for index, _ in order] == [0, 1, 2, 0, 1, 2]
    assert order[4][1] - order[0][1] >= 1
    assert shared.set.await_args.kwargs == {"nx": True, "px": 260}
    assert budget._slot == RequestBudget(shared, "a")._slot
    assert budget._slot != RequestBudget(shared, "b")._slot
    shared.set.side_effect = TimeoutError
    with pytest.raises(HikOpenApiError) as error:
        await budget.acquire()
    assert error.value.code == "QUOTA"


async def test_backoff_decode_recovery_and_fresh_frame(monkeypatch):
    cloud = AsyncMock()
    cloud.capture_snapshot.side_effect = [
        HikOpenApiTimeoutError(), HikOpenApiTimeoutError(), HikOpenApiEncryptedError(),
        b"bad-jpeg", JPEG,
    ]
    monkeypatch.setattr(camera, "get_or_create_hik_openapi_client", lambda team: cloud)
    reader = CameraReader(_config())
    health = AsyncMock()
    monkeypatch.setattr(reader, "_report_health", health)
    attempts = []

    async def delay(seconds):
        attempts.append((seconds, reader.state.status))
        assert not reader.state.latest_jpeg and not reader.state.frames_received

    monkeypatch.setattr(camera.asyncio, "sleep", delay)
    stream = reader.stream()
    frame = await anext(stream)
    await stream.aclose()
    assert attempts == [(60, "timeout"), (120, "timeout"), (240, "encrypted"), (300, "offline")]
    assert health.await_args_list[0].args[0] == "OPEN000555"
    assert health.await_args_list[-1].args[0] is None
    assert health.await_count == 4  # repeated timeout is not a transition
    assert cloud.channel_online_after_timeout.await_count == 2
    assert reader.state.latest_jpeg == frame.jpeg == JPEG and frame.image.shape == IMAGE.shape
    assert reader.state.status == "online" and reader.state.frames_received == 1
    assert not reader.state.retry_at


@pytest.mark.parametrize("online", [False, True, None])
async def test_timeout_reports_inventory_status_without_advancing_frame(monkeypatch, online):
    cloud = AsyncMock()
    fresh = cv2.imencode(".jpg", IMAGE + 1)[1].tobytes()
    cloud.capture_snapshot.side_effect = [JPEG, HikOpenApiTimeoutError(), fresh]
    cloud.channel_online_after_timeout.return_value = online
    monkeypatch.setattr(camera, "get_or_create_hik_openapi_client", lambda team: cloud)
    reader = CameraReader(_config())
    health = AsyncMock()
    monkeypatch.setattr(reader, "_report_health", health)
    stream = reader.stream()
    assert (await anext(stream)).jpeg == JPEG
    cloud.channel_online_after_timeout.assert_not_awaited()
    last_frame_at = reader.state.last_frame_at

    async def delay(seconds):
        if seconds < 60:
            return
        assert reader.state.frames_received == 1 and reader.state.latest_jpeg == JPEG
        assert reader.state.last_frame_at == last_frame_at
        error = reader.state.last_error
        if online is False:
            assert reader.state.status == "offline"
            assert "Hik-Connect" in error and "OPEN000555" not in error
            assert health.await_args.args[0] == "OFFLINE"
        else:
            assert reader.state.status == "timeout" and "OPEN000555" in error
            assert ("числится онлайн" in error) == (online is True)
            assert health.await_args.args[0] == "OPEN000555"

    monkeypatch.setattr(camera.asyncio, "sleep", delay)
    assert (await anext(stream)).jpeg == fresh
    await stream.aclose()
    cloud.channel_online_after_timeout.assert_awaited_once_with("TEST", 1)
    assert reader.state.status == "online" and reader.state.frames_received == 2
    assert not reader.state.last_error


async def test_processor_forwards_only_trigger_frame_without_relying_on_bytetrack(monkeypatch):
    tracker = ZoneTracker("hc-test", "default", "salon", [GUEST], poll_interval_sec=5)
    detector, bus = AsyncMock(), AsyncMock()
    detector.detect.side_effect = [[_person("ignored")] for _ in range(3)]
    capture, arrival = AsyncMock(), AsyncMock()
    monkeypatch.setattr(incidents, "handle_detection", capture)
    monkeypatch.setattr(incidents, "guest_arrival", arrival)
    monkeypatch.setattr(rules, "load_policy", AsyncMock(return_value=POLICY))
    reader = CameraReader(_config())
    reader.state.status = "online"
    processor = CameraProcessor(reader, detector, None, None, AsyncMock(), bus, tracker)
    for i in range(3):
        frame = CameraFrame("hc-test", "default", i, i * 5000, IMAGE, jpeg=JPEG + bytes([i]))
        await processor.process_frame(frame)
    assert reader.state.analysis_status == "zones_only"
    arrival.assert_awaited_once()
    assert arrival.await_args.args[1] == JPEG + bytes([1])
    capture.assert_awaited_once()
    assert capture.await_args.args[1] == JPEG + bytes([2])
    assert capture.await_args.args[0].payload["remark_code"] == GUEST_CODE
    for call in bus.publish.await_args_list:
        event = call.args[0]
        assert event.type in {EventType.OCCUPANCY_UPDATE, EventType.ZONE_ENTERED}
        assert event.to_json()


async def test_preview_survives_ai_outage(monkeypatch):
    cloud = AsyncMock()
    cloud.capture_snapshot.return_value = JPEG
    monkeypatch.setattr(camera, "get_or_create_hik_openapi_client", lambda team: cloud)
    monkeypatch.setattr(CameraReader, "_report_health", AsyncMock())
    manager = PipelineManager()
    monkeypatch.setattr(manager, "_ensure_models", AsyncMock(side_effect=RuntimeError()))
    manager.add_camera(_config())
    try:
        async with asyncio.timeout(2):
            while manager.list_cameras()[0]["analysis_status"] != "unavailable":
                await asyncio.sleep(0.01)
        assert manager.latest_snapshot("hc-test") == JPEG
        assert manager.list_cameras()[0]["stream_status"] == "online"
        manager.remove_camera("hc-test")
        assert manager.latest_snapshot("hc-test") is None
    finally:
        await manager.shutdown()


async def test_import_scoping_and_no_extra_cloud_request_for_preview(monkeypatch):
    url = os.getenv("EDGE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set EDGE_TEST_DATABASE_URL to an isolated migrated PostgreSQL")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    salon, other = (str(uuid4()) for _ in range(2))
    serial = uuid4().hex
    principal = TenantContext("__all__", "superadmin")
    cloud = AsyncMock()
    cloud.list_cameras.return_value = [
        HikOpenCamera("desk", "Стойка", serial, 1, True),
        HikOpenCamera("office", "Кабинет", serial, 2, False),
    ]
    cloud.list_devices.return_value = [
        HikOpenDevice(serial, "NVR", True), HikOpenDevice("secret", "Secret", True),
    ]
    cloud.capture_snapshot.return_value = JPEG
    manager = PipelineManager()
    for module in (hikconnect, cameras, zones):
        monkeypatch.setattr(module, "get_manager", lambda: manager)
    for module in (hikconnect, camera):
        monkeypatch.setattr(module, "get_or_create_hik_openapi_client", lambda team: cloud)
    monkeypatch.setattr(CameraReader, "_report_health", AsyncMock())
    monkeypatch.setattr(manager, "_ensure_models", AsyncMock(side_effect=RuntimeError()))

    async def db():
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.dependency_overrides[get_current_tenant] = lambda: principal
    app.dependency_overrides[get_db] = db
    for module in (cameras, hikconnect, zones):
        app.include_router(module.router)
    try:
        async with sessions() as session, session.begin():
            for sid in (salon, other):
                session.add(Tenant(id=sid, name=sid, slug=sid))
            await session.flush()
            session.add(CameraRecord(
                id=f"hik-{serial}-ch1", tenant_id=other, url="demo",
                ezviz_serial=serial, ezviz_channel=1,
            ))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            registry = "/hikconnect/cameras?include_bindings=true"
            body = {"device_serial": serial, "channel_no": 1, "tenant_id": salon, "create_only": True}
            # A legacy app binding on the same recorder must not block OpenAPI.
            inventory = (await client.get(registry)).json()["cameras"]
            assert [row["binding"] for row in inventory] == [None, None]
            response = await client.post("/hikconnect/import", json=body)
            assert response.status_code == 200, response.text
            row = response.json()
            assert row["source_type"] == "hikconnect_openapi"
            assert row["tenant_id"] == salon and row["id"].startswith("hc-")
            cid = row["id"]
            # Prevent overwrites if a second operator saw the same free channel.
            duplicate = await client.post("/hikconnect/import", json={**body, "name": "Дубликат"})
            assert duplicate.status_code == 409
            conflict = await client.post("/hikconnect/import", json={**body, "tenant_id": other})
            assert conflict.status_code == 409
            inventory = (await client.get(registry)).json()["cameras"]
            assert inventory[0]["binding"] == {"tenant_id": salon, "name": "Стойка", "enabled": True}
            assert inventory[1]["binding"] is None
            async with asyncio.timeout(2):
                while not manager.latest_snapshot(cid):
                    await asyncio.sleep(0.01)
            cloud.capture_snapshot.assert_awaited_once()
            photo = f"/cameras/{cid}/snapshot"
            principal.tenant_id, principal.role = salon, "admin"
            assert (await client.get(photo)).content == JPEG
            cloud.capture_snapshot.assert_awaited_once()
            visible = (await client.get("/hikconnect/cameras")).json()["cameras"]
            assert len(visible) == 1 and visible[0]["channel_no"] == 1 and "binding" not in visible[0]
            assert (await client.get(registry)).status_code == 403
            assert (await client.post("/hikconnect/import", json={**body, "channel_no": 2})).status_code == 403
            assert len((await client.get("/hikconnect/devices")).json()["devices"]) == 1
            assert (await client.get("/hikconnect/teams")).status_code == 403
            assert (await client.get(f"/hikconnect/snapshot/{serial}?channel=2")).status_code == 404
            zone = {"name": "Пост", "zone_type": "staff_desk", "polygon": POLYGON}
            assert (await client.post(f"/zones/camera/{cid}", json=zone)).status_code == 200
            principal.tenant_id = other
            assert (await client.get(photo)).status_code == 404
            assert (await client.get(f"/hikconnect/snapshot/{serial}")).status_code == 404
            assert (await client.get("/hikconnect/cameras")).json()["cameras"] == []
            assert (await client.get("/cameras/")).json() == []
            assert (await client.post(f"/zones/camera/{cid}", json=zone)).status_code == 404
            assert (await client.post("/hikconnect/import", json=body)).status_code == 403
            body["tenant_id"] = other
            assert (await client.post("/hikconnect/import", json=body)).status_code == 403
            assert (await client.delete(f"/cameras/{cid}")).status_code == 403
            principal.role = "viewer"
            assert (await client.get(registry)).status_code == 403
            assert (await client.get("/hikconnect/teams")).status_code == 403
            assert (await client.get("/hikconnect/devices")).json()["devices"] == []
            assert (await client.post("/hikconnect/import", json=body)).status_code == 403
            cloud.capture_snapshot.assert_awaited_once()
    finally:
        await manager.shutdown()
        async with sessions() as session, session.begin():
            await session.execute(delete(Tenant).where(Tenant.id.in_([salon, other])))
        await engine.dispose()


async def test_cached_camera_frames_never_confirm_incidents(monkeypatch):
    cloud = AsyncMock()
    fresh = JPEG + b"\0"
    cloud.capture_snapshot.side_effect = [JPEG, JPEG, JPEG, JPEG, fresh]
    monkeypatch.setattr(camera, "get_or_create_hik_openapi_client", lambda team: cloud)
    reader = CameraReader(_config())
    health = AsyncMock()
    monkeypatch.setattr(reader, "_report_health", health)
    monkeypatch.setattr(camera.asyncio, "sleep", AsyncMock())
    stream = reader.stream()
    assert (await anext(stream)).jpeg == JPEG
    assert (await anext(stream)).jpeg == fresh
    await stream.aclose()
    assert reader.state.frames_received == 2
    assert health.await_args_list[1].args[0] == "STALE"
    assert reader.state.status == "online"


def test_capture_intervals_fit_confirmation_and_freshness_limits():
    for interval in (2, 31):
        with pytest.raises(ValidationError):
            hikconnect.ImportCameraBody(device_serial="T", poll_interval_sec=interval)
    assert hikconnect.ImportCameraBody(device_serial="T").poll_interval_sec == 5


def test_single_missed_observation_does_not_restart_reported_absence():
    reception = ZoneConfig("rec", "Стойка", "reception", POLYGON, staff_required=True)
    tracker = ZoneTracker("cam", "desk", "tenant", [reception, DESK], poll_interval_sec=5)
    for sec in range(0, 180, 5):
        assert not _observe(tracker, sec, [])
    assert _observe(tracker, 180, [])
    assert not _observe(tracker, 185, [_person("passing", 20)])
    assert not tracker.ended
    assert not _observe(tracker, 190, [])
    assert not _observe(tracker, 195, [])
    event, = _observe(tracker, 200, [])
    assert event.payload["samples"] == 3 and event.payload["absence_minutes"] == 3.3
    for sec in (205, 210):
        assert not _observe(tracker, sec, [_person("staff", 20)])
    assert tracker.ended == [("rec", EMPTY_CODE)]
    for sec in range(215, 395, 5):
        assert not _observe(tracker, sec, [])
    assert _observe(tracker, 395, [])


def test_different_guest_after_miss_needs_new_interval():
    tracker = ZoneTracker("cam", "door", "tenant", [GUEST], poll_interval_sec=5)
    for sec in (0, 5, 10):
        _observe(tracker, sec, [_person("guest", 34)])
    assert not _observe(tracker, 15, [])
    assert not _observe(tracker, 20, [_person("other", 110)])
    assert tracker.ended == [("door", GUEST_CODE)]
