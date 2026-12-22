"""Sparse reception checks on synthetic frames, without models or external services."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from sentinel.core.events import EventType
from sentinel.pipeline.camera import CameraConfig, CameraFrame, CameraReader
from sentinel.pipeline.processor import CameraProcessor
from sentinel.services.ai.zone_tracker import EMPTY_CODE, GUEST_CODE, ZoneConfig, ZoneTracker
from sentinel.services.analytics import incidents, rules

IMAGE = np.zeros((120, 160, 3), dtype=np.uint8)
RECEPTION = ZoneConfig("r", "Стойка", "reception", [(0, 0), (80, 0), (80, 120), (0, 120)],
                       staff_required=True, max_absence_seconds=15)
DESK = ZoneConfig("d", "Кресло", "staff_desk", [(0, 20), (40, 20), (40, 100), (0, 100)])
DOOR = ZoneConfig("e", "Вход", "entrance", [(90, 0), (160, 0), (160, 120), (90, 120)],
                  max_wait_seconds=15)


@pytest.fixture
def processor(monkeypatch):
    reader = CameraReader(CameraConfig("cam", "", source_type="hikconnect_openapi"))
    reader.state.status = "online"
    tracker = ZoneTracker("cam", "default", "legacy", [DESK, RECEPTION, DOOR], poll_interval_sec=5)
    policy = {"open": True, "rules": {EMPTY_CODE: {"enabled": True}, GUEST_CODE: {"enabled": True}}}
    monkeypatch.setattr(rules, "load_policy", AsyncMock(return_value=policy))
    for fn in ("handle_detection", "end_detection", "guest_arrival"):
        monkeypatch.setattr(incidents, fn, AsyncMock())
    detector = AsyncMock()
    detector.detect.return_value = []
    detector.desk_person_possible.return_value = False
    return CameraProcessor(reader, detector, None, None, AsyncMock(), AsyncMock(), tracker)


def frame(index):
    return CameraFrame("cam", "default", index, index * 5000, IMAGE, jpeg=bytes([index]))


def person(x):
    return SimpleNamespace(cx=x, cy=55, bbox=[x - 6, 12, x + 6, 98])


async def test_person_in_desk_crop_at_threshold_requires_a_new_interval(processor):
    check = processor.detection.desk_person_possible
    for i in range(3):
        await processor.process_frame(frame(i))
    assert processor.zone_tracker.reception_timer()["observed_sec"] == 10
    check.return_value = True
    await processor.process_frame(frame(3))
    check.assert_awaited_with(IMAGE, [DESK.polygon])
    assert processor.zone_tracker.reception_timer() == {
        "state": "uncertain", "observed_sec": 0, "threshold_sec": 15, "samples": 0,
    }
    assert processor.bus.publish.await_args.args[0].payload == {"count": 0}
    processor.heatmap.update.assert_awaited_with("cam", [])
    incidents.guest_arrival.assert_not_awaited()

    check.return_value = False
    for i in range(4, 7):
        await processor.process_frame(frame(i))
    incidents.handle_detection.assert_not_awaited()
    await processor.process_frame(frame(7))
    incidents.handle_detection.assert_awaited_once()
    event, jpeg = incidents.handle_detection.await_args.args
    assert event.type == EventType.STAFF_ABSENT and jpeg == frame(7).jpeg


async def test_weak_desk_evidence_does_not_hide_a_separate_guest(processor):
    processor.detection.desk_person_possible.return_value = True
    processor.detection.detect.return_value = [person(120)]
    for i in range(4):
        await processor.process_frame(frame(i))
    assert processor.zone_tracker.reception_timer()["state"] == "uncertain"
    incidents.guest_arrival.assert_awaited_once()
    incidents.handle_detection.assert_awaited_once()
    event = incidents.handle_detection.await_args.args[0]
    assert event.type == EventType.CLIENT_UNATTENDED and event.payload["zone_id"] == DOOR.id


@pytest.mark.parametrize("reason", ["occupied", "uncalibrated", "optional", "closed", "disabled"])
async def test_desk_check_skips_irrelevant_frames(processor, reason):
    if reason == "occupied":
        processor.detection.detect.return_value = [person(20)]
    elif reason == "uncalibrated":
        processor.zone_tracker.reload_zones([RECEPTION])
    elif reason == "optional":
        processor.zone_tracker.reload_zones([DESK, replace(RECEPTION, staff_required=False)])
    elif reason == "closed":
        rules.load_policy.return_value["open"] = False
    else:
        rules.load_policy.return_value["rules"][EMPTY_CODE]["enabled"] = False
    await processor.process_frame(frame(0))
    assert processor.reader.state.analysis_status == "zones_only"
    processor.detection.desk_person_possible.assert_not_awaited()
    if reason == "occupied":
        assert processor.zone_tracker.reception_timer()["state"] == "occupied"


@pytest.mark.parametrize("reason", ["inference_error", "camera_offline"])
async def test_failed_desk_check_cannot_confirm_absence(processor, reason):
    async def interrupted_check(image, polygons):
        if reason == "inference_error":
            raise RuntimeError("unavailable")
        processor.reader.state.status = "offline"
        return False

    for i in range(3):
        await processor.process_frame(frame(i))
    processor.detection.desk_person_possible.side_effect = interrupted_check
    await processor.process_frame(frame(3))
    incidents.handle_detection.assert_not_awaited()
    if reason == "inference_error":
        assert processor.reader.state.analysis_status == "error"
        assert processor.zone_tracker.reception_timer() is None
    else:
        assert processor.zone_tracker.reception_timer()["state"] == "paused"


def test_two_uncertain_frames_end_the_previous_absence_without_reconfirmation():
    tracker = ZoneTracker("cam", "default", "legacy", [DESK, RECEPTION], poll_interval_sec=5)
    for i in range(4):
        events = tracker.update([], {}, timestamp_ms=i * 5000)
    assert [event.type for event in events] == [EventType.STAFF_ABSENT]
    assert not tracker.update([], {}, timestamp_ms=25_000, desk_uncertain=True)
    assert not tracker.ended
    assert not tracker.update([], {}, timestamp_ms=30_000, desk_uncertain=True)
    assert tracker.ended == [(RECEPTION.id, EMPTY_CODE)]
