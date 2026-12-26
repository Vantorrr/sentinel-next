"""Sparse camera clock and reception diagnostics. No camera, Redis or DB required."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from sentinel.core.events import EventType
from sentinel.services.ai.zone_tracker import EMPTY_CODE, ZoneConfig, ZoneTracker

AREA = [(0, 0), (100, 0), (100, 100), (0, 100)]
RECEPTION = ZoneConfig("r", "Стойка", "reception", AREA, staff_required=True)
PERSON = SimpleNamespace(track_id="1", cx=30, cy=30)
STAFF = {"1": {"category": "staff"}}


def _tracker(*zones, interval=5):
    return ZoneTracker("camera", "location", "tenant", list(zones), poll_interval_sec=interval)


def _frame(tracker, second, *, gap=False, person=None, policy=None):
    return tracker.update(
        [PERSON] if person is not None else [], person or {},
        timestamp_ms=round(second * 1000), snapshot_gap=gap, policy=policy,
    )


def test_activity_counts_fresh_checks_once_across_duplicate_zones_pauses_and_recovery():
    tracker = _tracker(RECEPTION, replace(RECEPTION, id="second"))
    assert tracker.reception_activity(0) is None
    _frame(tracker, 1, person=STAFF)
    _frame(tracker, 6, person={})
    _frame(tracker, 11)
    _frame(tracker, 11)
    _frame(tracker, 7)
    _frame(tracker, 18, gap=True)
    tracker.pause()
    assert tracker.reception_timer()["state"] == "paused"
    assert tracker.reception_activity(19) == {
        "window_minutes": 15, "occupied": 1, "uncertain": 1, "not_seen": 2, "pauses": 1,
    }
    _frame(tracker, 70)
    assert tracker.reception_activity(901) == {
        "window_minutes": 15, "occupied": 0, "uncertain": 1, "not_seen": 3, "pauses": 2,
    }
    assert tracker.reception_activity(970) is None


def test_activity_respects_schedule_and_rule_scope():
    tracker = _tracker(RECEPTION)
    for policy in ({"open": False}, {"open": True, "rules": {}}):
        _frame(tracker, 0)
        assert tracker.reception_activity(0)["not_seen"] == 1
        _frame(tracker, 5, policy=policy)
        assert tracker.reception_activity(5) is None
        tracker.reset()
    _frame(tracker, 10)
    tracker.reload_zones([RECEPTION])
    assert tracker.reception_activity(10) is None


@pytest.mark.parametrize("delay,flag", [(8, True), (12, True), (15, False), (30, False)])
def test_reception_preserves_observed_time_but_requires_three_new_frames(delay, flag):
    tracker = _tracker(RECEPTION)
    for second in range(0, 180, 5):
        assert not _frame(tracker, second)
    resumed = 175 + delay
    assert not _frame(tracker, resumed, gap=flag)
    assert tracker.reception_timer() == {
        "state": "counting", "observed_sec": 175, "threshold_sec": 180, "samples": 1,
    }
    # Duplicate and out-of-order frames neither confirm nor change the timer.
    assert not _frame(tracker, resumed, gap=True)
    assert not _frame(tracker, resumed - 1)
    assert not _frame(tracker, resumed + 5)
    assert tracker.reception_timer() == {
        "state": "counting", "observed_sec": 180, "threshold_sec": 180, "samples": 2,
    }
    event, = _frame(tracker, resumed + 10)
    assert event.type == EventType.STAFF_ABSENT
    assert event.payload["absence_minutes"] == 3.1
    assert event.payload["absence_started_ms"] == 0
    assert event.payload["absence_seconds"] == 185
    assert tracker.reception_timer() == {
        "state": "confirmed", "observed_sec": 185, "threshold_sec": 180, "samples": 3,
    }


def test_final_time_includes_the_last_positive_frame_between_reconfirmations():
    tracker = _tracker(RECEPTION)
    for second in range(0, 180, 5):
        assert not _frame(tracker, second)
    first, = _frame(tracker, 180)
    assert first.payload["absence_seconds"] == 180
    for second in (185, 190):
        assert not _frame(tracker, second)
    for second in (195, 200):
        assert not _frame(tracker, second, person=STAFF)
    assert tracker.ended == [("r", EMPTY_CODE)]
    timing = tracker.take_final_desk_timing("r")
    assert (timing.started_ms, timing.last_ms, timing.seconds) == (0, 190000, 190)
    assert tracker.take_final_desk_timing("r") is None
    for second in range(205, 385, 5):
        assert not _frame(tracker, second)
    again, = _frame(tracker, 385)
    assert again.payload["absence_started_ms"] == 205000
    assert again.payload["absence_seconds"] == 180


def test_desk_time_does_not_count_an_uncertain_segment_or_rearm_early():
    tracker = _tracker(replace(RECEPTION, max_absence_seconds=10))
    for second in (0, 5, 10):
        _frame(tracker, second)
    assert not _frame(tracker, 15, person=STAFF)
    assert not _frame(tracker, 20)
    assert not _frame(tracker, 25)
    continued, = _frame(tracker, 30)
    assert continued.payload["absence_started_ms"] == 0
    assert continued.payload["absence_seconds"] == 20
    assert tracker.reception_timer()["observed_sec"] == 20
    assert not _frame(tracker, 38, gap=True)
    for second in (43, 48):
        assert not _frame(tracker, second, person=STAFF)
    # One fresh sample after an outage is not a new confirmation.
    final = tracker.take_final_desk_timing("r")
    assert (final.seconds, final.last_ms) == (20, 30000)


def test_multiple_recoveries_preserve_only_observed_seconds():
    tracker = _tracker(replace(RECEPTION, max_absence_seconds=25))
    for second in (0, 5, 10, 25, 30, 38, 45, 50):
        assert not _frame(tracker, second, gap=second in {38, 45})
    assert tracker.reception_timer()["observed_sec"] == 20
    assert _frame(tracker, 55)


def test_reported_absence_reconfirms_instead_of_waiting_another_three_minutes():
    tracker = _tracker(RECEPTION)
    for second in range(0, 180, 5):
        assert not _frame(tracker, second)
    assert _frame(tracker, 180)
    assert not _frame(tracker, 190, gap=True)
    assert not tracker.ended
    assert not _frame(tracker, 195)
    event, = _frame(tracker, 200)
    assert event.payload["absence_minutes"] == 3.2
    assert event.payload["samples"] == 3
    assert not tracker.ended


@pytest.mark.parametrize("interval", [5, 20])
def test_over_thirty_seconds_is_a_hard_break_even_with_slow_polling(interval):
    tracker = _tracker(RECEPTION, interval=interval)
    for second in (0, 5, 10):
        _frame(tracker, second)
    assert not _frame(tracker, 40.001)
    assert tracker.reception_timer()["observed_sec"] == 0
    assert tracker.reception_timer()["samples"] == 1


@pytest.mark.parametrize("reason", ["reset", "reload", "closed", "disabled", "staff", "ambiguous"])
def test_reset_conditions_abandon_the_incomplete_interval(reason):
    tracker = _tracker(RECEPTION)
    for second in range(0, 180, 5):
        _frame(tracker, second)
    if reason == "reset":
        tracker.reset()
    elif reason == "reload":
        tracker.reload_zones([RECEPTION])
    elif reason in {"closed", "disabled"}:
        policy = {"open": reason != "closed", "rules": {EMPTY_CODE: {"enabled": False}}}
        _frame(tracker, 185, gap=True, policy=policy)
    else:
        _frame(tracker, 185, gap=True, person=STAFF if reason == "staff" else {})
    if reason in {"staff", "ambiguous"}:
        assert tracker.reception_timer() == {
            "state": "occupied" if reason == "staff" else "uncertain",
            "observed_sec": 0, "threshold_sec": 180, "samples": 0,
        }
    else:
        assert tracker.reception_timer() is None
    for second in (190, 195, 200):
        assert not _frame(tracker, second)
    assert tracker.reception_timer()["observed_sec"] == 10


def test_disabling_and_reenabling_does_not_restore_confirmed_absence():
    tracker = _tracker(replace(RECEPTION, max_absence_seconds=10))
    for second in (0, 5, 10):
        _frame(tracker, second)
    assert tracker.reception_timer()["state"] == "confirmed"
    disabled = {"open": True, "rules": {EMPTY_CODE: {"enabled": False}}}
    assert not _frame(tracker, 15, policy=disabled)
    assert tracker.reception_timer() is None
    assert tracker.ended == [("r", EMPTY_CODE)]
    assert not _frame(tracker, 20)
    assert tracker.reception_timer()["observed_sec"] == 0


def test_large_gap_neither_carries_guest_arrival_nor_waiting_timer():
    tracker = _tracker(
        replace(RECEPTION, max_wait_seconds=15),
        ZoneConfig("door", "Вход", "entrance", AREA, max_wait_seconds=15),
    )
    guest = {"1": {"category": "guest"}}
    assert not _frame(tracker, 0, person=guest)
    assert len(_frame(tracker, 5, person=guest)) == 2
    assert not _frame(tracker, 20, person=guest)
    assert tracker.reception_timer()["observed_sec"] == 5
    arrivals = _frame(tracker, 25, person=guest)
    assert len(arrivals) == 2 and all(e.type == EventType.ZONE_ENTERED for e in arrivals)
    assert not _frame(tracker, 30, person=guest)
    events = _frame(tracker, 35, person=guest)
    assert len(events) == 2 and all(e.type == EventType.CLIENT_UNATTENDED for e in events)


def test_diagnostics_use_enabled_reception_only_and_most_advanced_fraction():
    entrance = ZoneConfig("door", "Вход", "entrance", AREA, staff_required=True)
    tracker = _tracker(entrance, replace(RECEPTION, staff_required=False))
    assert tracker.reception_timer() is None
    _frame(tracker, 0)
    assert tracker.reception_timer() is None
    tracker.reload_zones([entrance, RECEPTION, replace(RECEPTION, id="r2", max_absence_seconds=60)])
    for second in (0, 5, 10):
        _frame(tracker, second)
    timer = tracker.reception_timer()
    assert timer == {"state": "counting", "observed_sec": 10, "threshold_sec": 60, "samples": 3}
    timer["observed_sec"] = 42
    assert tracker.reception_timer()["observed_sec"] == 10
    rule = {"enabled": True, "params_json": {"max_absence_seconds": 15}}
    _frame(tracker, 15, policy={"open": True, "rules": {EMPTY_CODE: rule}})
    assert tracker.reception_timer()["state"] == "confirmed"
    assert tracker.reception_timer()["threshold_sec"] == 15


def test_continuous_stream_still_resets_after_ordinary_gap():
    tracker = _tracker(RECEPTION, interval=None)
    for second in (0, 5, 10):
        _frame(tracker, second)
    _frame(tracker, 19, gap=True)
    assert tracker.reception_timer()["observed_sec"] == 0
