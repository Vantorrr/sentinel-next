"""Sparse guest observations and replayed recorder frames, using a local clock."""

from types import SimpleNamespace
from unittest.mock import call

import pytest

from sentinel.core.events import EventType
from sentinel.services.ai.zone_tracker import GUEST_CODE, ZoneConfig, ZoneTracker
from tests.test_snapshot_recovery import FRESH, JPEG, NEW, Capture


def _tracker(threshold=15, interval=5, zone_type="entrance"):
    zone = ZoneConfig(
        "door", "Вход", zone_type, [(0, 0), (100, 0), (100, 100), (0, 100)],
        max_wait_seconds=threshold,
    )
    return ZoneTracker("camera", "location", "tenant", [zone], poll_interval_sec=interval)


def _frame(tracker, second, *, gap=False, person="guest"):
    tracks = [SimpleNamespace(track_id="1", cx=30, cy=30)] if person else []
    return tracker.update(
        tracks, {"1": {"category": "guest", "person_id": person}},
        timestamp_ms=round(second * 1000), snapshot_gap=gap,
    )


@pytest.mark.parametrize("zone_type", ["entrance", "reception", "waiting"])
@pytest.mark.parametrize("delay", [5, 8, 12.5])
def test_short_gap_freezes_wait_then_requires_three_fresh_matches(zone_type, delay):
    tracker = _tracker(zone_type=zone_type)
    assert not _frame(tracker, 0)
    entered, = _frame(tracker, 5)
    assert entered.type == EventType.ZONE_ENTERED
    assert not _frame(tracker, 10)
    recovered = 10 + delay
    assert not _frame(tracker, recovered, gap=True)
    assert not _frame(tracker, recovered + 5)
    event, = _frame(tracker, recovered + 10)
    assert event.type == EventType.CLIENT_UNATTENDED
    assert event.payload["samples"] == 3
    assert event.payload["wait_minutes"] == round(20 / 60, 1)


def test_no_guest_arrival_or_wait_across_a_pending_entry_and_missed_snapshot():
    tracker = _tracker()
    assert not _frame(tracker, 0)
    assert not _frame(tracker, 10, gap=True)
    assert not tracker.arrivals
    entered, = _frame(tracker, 15)
    assert entered.type == EventType.ZONE_ENTERED
    assert not _frame(tracker, 20)
    event, = _frame(tracker, 25)
    assert event.type == EventType.CLIENT_UNATTENDED


def test_gap_preserves_identity_check_instead_of_transferring_wait_to_next_guest():
    tracker = _tracker()
    for second in (0, 5, 10):
        _frame(tracker, second)
    assert not _frame(tracker, 18, gap=True, person="other")
    for second in (23, 28):
        assert not _frame(tracker, second, person="other")
    event, = _frame(tracker, 33, person="other")
    assert event.person_id == "other" and event.type == EventType.CLIENT_UNATTENDED


def test_pending_exit_needs_two_fresh_empty_frames_after_gap():
    tracker = _tracker(threshold=10)
    for second in (0, 5, 10):
        _frame(tracker, second)
    assert not _frame(tracker, 15, person=None)
    assert not _frame(tracker, 23, gap=True, person=None)
    assert not tracker.ended
    exited, = _frame(tracker, 28, person=None)
    assert tracker.ended == [("door", GUEST_CODE)]
    assert exited.type == EventType.ZONE_EXITED and exited.payload["dwell_seconds"] == 15


def test_snapshot_flag_does_not_change_continuous_stream_wait():
    tracker = _tracker(threshold=10, interval=None)
    _frame(tracker, 0)
    _frame(tracker, 5, gap=True)
    event, = _frame(tracker, 10)
    assert event.type == EventType.CLIENT_UNATTENDED and event.track_id == "1"


def _static_jpeg(stamp):
    # Same pixels, new JPEG comment. Fresh static scenes must remain observable.
    return NEW[:2] + b"\xff\xfe\x00\x03" + bytes([stamp]) + NEW[2:]


async def test_replay_history_is_bounded_and_starts_at_last_preview(monkeypatch):
    fresh = [_static_jpeg(index) for index in range(4)]
    run = Capture(monkeypatch, JPEG, *fresh, JPEG, FRESH)
    run.reader.state.latest_jpeg = JPEG
    frames = [await anext(run.stream) for _ in range(5)]
    await run.stream.aclose()
    assert [frame.jpeg for frame in frames] == [*fresh, JPEG]
    assert [frame.snapshot_gap for frame in frames] == [True, False, False, False, False]


async def test_cached_alternating_jpegs_never_advance_observations(monkeypatch):
    fourth, fifth = _static_jpeg(1), _static_jpeg(2)
    run = Capture(monkeypatch, JPEG, FRESH, JPEG, FRESH, NEW, FRESH, fourth, fifth)
    first, second, third = [await anext(run.stream) for _ in range(3)]
    assert [first.jpeg, second.jpeg, third.jpeg] == [JPEG, FRESH, NEW]
    assert [first.snapshot_gap, second.snapshot_gap, third.snapshot_gap] == [False, False, True]
    assert run.reader.state.frames_received == 3 and run.cloud.capture_snapshot.await_count == 5
    assert all(row[3] == 2 and row[5] == FRESH and "STALE" in row[2] for row in run.errors)
    assert (await anext(run.stream)).snapshot_gap
    assert not (await anext(run.stream)).snapshot_gap
    await run.stream.aclose()
    assert [row[0] for row in run.errors] == [3, 6, 3]
    assert run.reader.state.retry_at == 0 and not run.reader.state.last_error
    run.health.assert_awaited_once_with(None, recovery=False)


async def test_long_replay_loop_causes_one_outage_and_one_recovery(monkeypatch):
    run = Capture(monkeypatch, *([JPEG, FRESH] * 5), NEW)
    for _ in range(2):
        await anext(run.stream)
    recovered = await anext(run.stream)
    await run.stream.aclose()
    assert recovered.jpeg == NEW and recovered.snapshot_gap and recovered.frame_id == 3
    assert [row[0] for row in run.errors] == [3, 6, 12, 20, 30, 30, 30, 30]
    run.gap.assert_called_once_with()
    assert run.health.await_args_list == [
        call(None, recovery=False), call("STALE"), call(None, recovery=True),
    ]
