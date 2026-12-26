"""Calibrated guest position, chair recheck and end-to-end sparse processing."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sentinel.core.events import EventType
from sentinel.services.ai.detection import DetectionService
from sentinel.services.ai.zone_tracker import ZoneConfig, ZoneTracker
from sentinel.services.analytics import desk_metrics, incidents
from tests.test_desk_detection import DESK as CROP, FRAME, box
from tests.test_desk_guard import RECEPTION, DESK, DOOR, frame, person, processor  # noqa: F401

COUNTER = ZoneConfig("pair", "Место гостя", "guest_desk", [(90, 0), (125, 0), (125, 120), (90, 120)])


def track(key, x):
    row = person(x)
    row.track_id = key
    return row


@pytest.mark.parametrize("rotation", [True, False])
async def test_counter_weak_detection_is_only_a_veto(rotation):
    detector = DetectionService()
    detector._ready = True
    detector._model = Mock(side_effect=AssertionError("unexpected full-frame pass"))
    weak = SimpleNamespace(boxes=[box(46, 16, 0.13)])
    strong = SimpleNamespace(boxes=[box(53, 46, 0.74)])
    detector._counter_model = Mock(side_effect=[[weak], [strong if rotation else weak]])
    try:
        assert await detector.counter_check(FRAME, [CROP]) == (True, rotation)
        assert all(call.kwargs["imgsz"] == 512 and call.kwargs["conf"] == .10
                   for call in detector._counter_model.call_args_list)
        detector._model.assert_not_called()
    finally:
        detector._executor.shutdown()


async def test_counter_failure_uses_standard_guard_without_guessing_contact():
    detector = DetectionService()
    detector._ready = True
    detector._counter_model = Mock(side_effect=RuntimeError("unavailable"))
    detector._model = Mock(return_value=[SimpleNamespace(boxes=[box(46, 16, 0.63)])])
    try:
        for _ in range(2):
            assert await detector.counter_check(FRAME, [CROP]) == (True, False)
        detector._counter_model.assert_called_once()
    finally:
        detector._executor.shutdown()


@pytest.mark.parametrize("staff,strong,guest,push", [
    (True, False, 110, False), (False, True, 110, False),
    (False, False, 110, True), (True, False, 145, True), (False, True, 145, True),
])
def test_counter_coverage_does_not_hide_unattended_door(staff, strong, guest, push):
    tracker = ZoneTracker("c", "l", "s", [DESK, RECEPTION, COUNTER, DOOR], 5)
    tracks = [track("guest", guest)]
    if staff:
        tracks.append(track("staff", 20))
    for i in range(4):
        events = tracker.update(
            tracks, {}, timestamp_ms=i * 5000, frame_width=160,
            desk_uncertain=not staff, counter_present=strong,
        )
        assert not any(e.payload["zone_id"] == COUNTER.id for e in events)
    assert any(e.type == EventType.CLIENT_UNATTENDED for e in events) is push


def test_second_guest_at_the_door_is_checked_during_counter_contact():
    tracker = ZoneTracker("c", "l", "s", [DESK, RECEPTION, COUNTER, DOOR], 5)
    for i in range(4):
        events = tracker.update(
            [track("a", 110), track("b", 145), track("s", 20)], {},
            timestamp_ms=i * 5000, frame_width=160,
        )
    assert [e.type for e in events] == [EventType.CLIENT_UNATTENDED]


async def test_counter_records_checks_with_no_alert_or_unnecessary_crops(processor, monkeypatch):
    save = AsyncMock()
    monkeypatch.setattr(desk_metrics, "record_check", save)
    processor.zone_tracker.reload_zones([DESK, RECEPTION, COUNTER, DOOR])
    processor.detection.detect.return_value = [person(110)]
    processor.detection.counter_check.return_value = (True, True)
    for i in range(4):
        await processor.process_frame(frame(i))
    assert save.await_count == 4
    assert save.await_args.args[-3:] == ("uncertain", False, True)
    processor.detection.detect.return_value = [person(20), person(110)]
    await processor.process_frame(frame(5))
    assert save.await_args.args[-3:] == ("occupied", True, False)
    assert processor.detection.counter_check.await_count == 4
    processor.detection.desk_person_possible.assert_not_awaited()
    incidents.handle_detection.assert_not_awaited()


def test_calibration_scope_requires_one_desk_per_side():
    for zones in ([DESK, RECEPTION, DOOR], [COUNTER, RECEPTION, DOOR],
                  [DESK, RECEPTION, DOOR, COUNTER, ZoneConfig("extra", "guest", "guest_desk", COUNTER.polygon)]):
        assert not ZoneTracker("c", "l", "s", zones, 5).calibrated_counter
    assert not ZoneTracker("c", "l", "s", [DESK, RECEPTION, COUNTER, DOOR]).calibrated_counter
