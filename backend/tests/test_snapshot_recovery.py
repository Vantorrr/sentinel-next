"""Offline-only checks for Hik-Connect retry timing, freshness and health transitions."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import cv2
import numpy as np
import pytest

from sentinel.pipeline import camera
from sentinel.pipeline.camera import CameraConfig, CameraReader, CameraStatus
from sentinel.services.ai.zone_tracker import ZoneConfig, ZoneTracker
from sentinel.services.hikconnect import openapi
from sentinel.services.hikconnect.openapi import (
    HikOpenApiClient,
    HikOpenApiEncryptedError,
    HikOpenApiError,
    HikOpenApiTimeoutError,
)

JPEG, FRESH, NEW = [
    cv2.imencode(".jpg", np.full((32, 32, 3), tone, dtype=np.uint8))[1].tobytes()
    for tone in (32, 64, 96)
]
SECRET = "https://private.invalid/image?Token=do-not-log"


class Capture:
    """A local clock, mocked cloud and state snapshot at each failed attempt."""

    def __init__(self, monkeypatch, *results, online=None):
        config = CameraConfig(
            id="camera-qa", url="", tenant_id="test", source_type="hikconnect_openapi",
            hik_channel=1, hik_serial="TEST", poll_interval_sec=5,
        )
        self.reader = CameraReader(config)
        self.stream = self.reader.stream()
        self.gap = Mock()
        self.reader.on_snapshot_gap = self.gap
        self.health = AsyncMock()
        self.errors = []
        self.now = 100.0
        self.cloud = AsyncMock()
        self.cloud.capture_snapshot.side_effect = results
        self.cloud.channel_online_after_timeout.return_value = online
        self.log = Mock()
        monkeypatch.setattr(camera, "logger", self.log)
        monkeypatch.setattr(self.reader, "_report_health", self.health)
        monkeypatch.setattr(camera, "get_or_create_hik_openapi_client", lambda team: self.cloud)
        monkeypatch.setattr(camera, "time", SimpleNamespace(
            monotonic=lambda: self.now, time=lambda: self.now,
        ))
        monkeypatch.setattr(camera, "asyncio", SimpleNamespace(
            sleep=self.sleep, to_thread=asyncio.to_thread,
        ))

    async def sleep(self, seconds):
        state = self.reader.state
        if state.last_error:
            assert state.retry_at == self.now + seconds
            self.errors.append((
                seconds, state.status, state.last_error, state.frames_received, state.last_frame_at,
                state.latest_jpeg, state.latest_jpeg_at, state.hik_channel_online, self.health.await_count,
            ))
        self.now += seconds


@pytest.mark.parametrize("error,code", [
    (HikOpenApiError("OPEN000556", SECRET), "OPEN000556"),
    (HikOpenApiError("NETWORK", SECRET), "NETWORK"),
    (HikOpenApiError("DOWNLOAD", SECRET), "DOWNLOAD"),
    (HikOpenApiError("OPEN000888", SECRET), "OPEN000888"),
    (HikOpenApiError("503", SECRET), "503"),
    (HikOpenApiError(SECRET, SECRET), "UNKNOWN"),
    (RuntimeError(SECRET), "UNKNOWN"),
    (b"bad jpeg", "NOT_JPEG"),
    (JPEG, "STALE"),
])
async def test_brief_failure_never_publishes_offline_or_fake_recovery(monkeypatch, error, code):
    run = Capture(monkeypatch, JPEG, error, FRESH)
    first = await anext(run.stream)
    stamp = run.reader.state.last_frame_at
    second = await anext(run.stream)
    await run.stream.aclose()
    (delay, status, message, count, at, jpeg, jpeg_at, inventory, alerts), = run.errors
    assert (delay, status, count, alerts) == (3, "online", 1, 1)
    assert at == stamp == jpeg_at and jpeg == first.jpeg == JPEG and inventory is None
    assert code in message and SECRET not in message
    assert second.frame_id == 2 and second.jpeg == FRESH and second.timestamp_ms > first.timestamp_ms
    assert second.snapshot_gap and not first.snapshot_gap
    assert run.reader.state.frames_received == 2 and run.reader.status == CameraStatus.ONLINE
    assert not run.reader.state.last_error and run.reader.state.retry_at == 0
    run.health.assert_awaited_once_with(None, recovery=False)
    run.gap.assert_not_called()
    run.cloud.channel_online_after_timeout.assert_not_awaited()
    log = run.log.warning.call_args
    text = log.args[0].format(*log.args[1:])
    assert "private.invalid" not in text and "do-not-log" not in text
    assert f"code={code}" in text and "type=" in text


async def test_capture_failure_retries_without_waiting_half_a_minute(monkeypatch):
    failure = HikOpenApiError("OPEN000556", SECRET)
    run = Capture(monkeypatch, JPEG, *([failure] * 6), FRESH)
    await anext(run.stream)
    assert (await anext(run.stream)).snapshot_gap
    await run.stream.aclose()
    assert [row[0] for row in run.errors] == [3, 5, 5, 5, 5, 5]
    run.gap.assert_called_once_with()
    assert run.health.await_args_list == [
        call(None, recovery=False), call("OPEN000556"), call(None, recovery=True),
    ]


async def test_recorder_commands_queue_independently_of_other_devices_and_downloads():
    client = HikOpenApiClient("key", "secret", http=AsyncMock(), budget=AsyncMock())
    client._ensure_token = AsyncMock()
    started, release, download = asyncio.Event(), asyncio.Event(), asyncio.Event()
    commands = []

    async def command(method, url, *, json, headers):
        serial, channel = json["deviceSerial"], json["channelNo"]
        commands.append((serial, channel))
        if serial == "NVR" and channel == 1:
            started.set()
            await release.wait()
        return SimpleNamespace(content=JPEG)

    async def jpeg(response, serial, channel):
        if serial == "NVR" and channel == 1:
            await download.wait()
        return JPEG

    client._http.request.side_effect = command
    client._snapshot_from_response = jpeg
    async with asyncio.timeout(2), asyncio.TaskGroup() as group:
        first = group.create_task(client.capture_snapshot("NVR", 1))
        await started.wait()
        second = group.create_task(client.capture_snapshot("nvr", 2))
        other = group.create_task(client.capture_snapshot("OTHER", 1))
        assert await other == JPEG
        assert commands == [("NVR", 1), ("OTHER", 1)]
        release.set()
        assert await second == JPEG
        assert commands[-1] == ("nvr", 2)
        assert not first.done()
        download.set()
        assert await first == JPEG
    assert client._budget.acquire.await_count == 3


async def test_slow_channel_hands_off_without_cancelling_or_releasing_next_turn(monkeypatch):
    client = HikOpenApiClient("key", "secret", http=AsyncMock(), budget=AsyncMock())
    client._ensure_token = AsyncMock()
    monkeypatch.setattr(openapi, "RECORDER_TURN_SECONDS", 0.02)
    started = [asyncio.Event() for _ in range(3)]
    release = [asyncio.Event() for _ in range(3)]

    async def command(method, url, *, json, headers):
        i = json["channelNo"] - 1
        started[i].set()
        await release[i].wait()
        return SimpleNamespace(content=JPEG)

    client._http.request.side_effect = command
    async with asyncio.timeout(2), asyncio.TaskGroup() as group:
        first = group.create_task(client.capture_snapshot("NVR", 1))
        await started[0].wait()
        monkeypatch.setattr(openapi, "RECORDER_TURN_SECONDS", 10)
        second = group.create_task(client.capture_snapshot("NVR", 2))
        await started[1].wait()
        assert not first.done()
        third = group.create_task(client.capture_snapshot("NVR", 3))
        release[0].set()
        assert await first == JPEG
        await asyncio.sleep(0)
        assert not started[2].is_set()
        second.cancel()
        await started[2].wait()
        release[2].set()
        assert await third == JPEG
    assert client._budget.acquire.await_count == 3


async def test_first_frame_after_two_misses_is_an_initial_connection(monkeypatch):
    run = Capture(monkeypatch, TimeoutError(), HikOpenApiError("NETWORK", SECRET), JPEG)
    first = await anext(run.stream)
    await run.stream.aclose()
    assert [row[:2] for row in run.errors] == [(3, "connecting"), (6, "connecting")]
    assert all(row[3:7] == (0, None, None, None) for row in run.errors)
    assert first.frame_id == 1
    run.health.assert_awaited_once_with(None, recovery=False)
    run.gap.assert_not_called()


async def test_third_failure_degrades_once_and_success_resets_delay(monkeypatch):
    run = Capture(
        monkeypatch, JPEG, HikOpenApiError("NETWORK", SECRET), RuntimeError(SECRET),
        HikOpenApiError("DOWNLOAD", SECRET), JPEG, JPEG, TimeoutError(),
        FRESH, TimeoutError(), NEW,
    )
    assert (await anext(run.stream)).jpeg == JPEG
    run.reader.state.last_analysis_ms = 100000
    assert (await anext(run.stream)).jpeg == FRESH
    assert run.reader.state.last_analysis_ms is None
    assert (await anext(run.stream)).jpeg == NEW
    await run.stream.aclose()
    assert [r[0] for r in run.errors] == [3, 6, 12, 20, 30, 30, 3]
    assert [r[1] for r in run.errors] == ["online"] * 2 + ["timeout"] * 4 + ["online"]
    assert [r[-1] for r in run.errors] == [1, 1, 2, 2, 2, 2, 3]
    assert [r[3] for r in run.errors] == [1] * 6 + [2]
    assert run.health.await_args_list == [
        call(None, recovery=False), call("DOWNLOAD"), call(None, recovery=True),
    ]
    run.gap.assert_called_once_with()


async def test_recovery_breaks_a_partially_confirmed_absence_timer(monkeypatch):
    run = Capture(monkeypatch, JPEG, FRESH, TimeoutError(), FRESH, TimeoutError(), NEW)
    run.reader.config.poll_interval_sec = 20
    zone = ZoneConfig(
        "desk", "Desk", "reception", [(0, 0), (32, 0), (32, 32), (0, 32)],
        staff_required=True, max_absence_seconds=50,
    )
    tracker = ZoneTracker("camera-qa", "default", "test", [zone], poll_interval_sec=20)
    run.reader.on_snapshot_gap = tracker.reset
    for _ in range(2):
        frame = await anext(run.stream)
        assert not tracker.update([], {}, timestamp_ms=frame.timestamp_ms)
    assert tracker.last_timer_check is not None
    # 41 s is still under the tracker's ordinary 45 s gap, but the camera
    # went through a confirmed outage. The new frame must start a new series.
    recovered = await anext(run.stream)
    await run.stream.aclose()
    assert recovered.timestamp_ms - frame.timestamp_ms == 41_000
    assert tracker.last_timer_check is None
    assert not tracker.update([], {}, timestamp_ms=recovered.timestamp_ms)


@pytest.mark.parametrize("elapsed,stale", [(30, False), (31, True)])
async def test_last_good_age_can_trigger_degradation_before_third_miss(monkeypatch, elapsed, stale):
    run = Capture(monkeypatch, JPEG, HikOpenApiError("NETWORK", SECRET), FRESH)
    await anext(run.stream)
    run.now += elapsed
    await anext(run.stream)
    await run.stream.aclose()
    assert run.errors[0][0:2] == (3, "timeout" if stale else "online")
    assert run.gap.call_count == int(stale)
    assert run.health.await_args_list == [call(None, recovery=False)] + (
        [call("NETWORK"), call(None, recovery=True)] if stale else []
    )


@pytest.mark.parametrize("failure,online,status,code", [
    (HikOpenApiTimeoutError(), True, "timeout", "OPEN000555"),
    (HikOpenApiTimeoutError(), None, "timeout", "OPEN000555"),
    (HikOpenApiTimeoutError(), False, "offline", "OFFLINE"),
    (HikOpenApiError("OPEN000554", SECRET), None, "offline", "OPEN000554"),
    (HikOpenApiError("OPEN000007", SECRET), None, "offline", "TOKEN"),
    (HikOpenApiEncryptedError(), None, "encrypted", "ENCRYPTED"),
])
async def test_recorder_and_credential_failures_still_use_long_backoff(
    monkeypatch, failure, online, status, code,
):
    run = Capture(monkeypatch, *([failure] * 5), FRESH, online=online)
    assert (await anext(run.stream)).jpeg == FRESH
    await run.stream.aclose()
    assert [r[0] for r in run.errors] == [60, 120, 240, 300, 300]
    assert all(r[1] == status and r[7] is online and r[3] == 0 for r in run.errors)
    assert run.health.await_args_list == [call(code), call(None, recovery=True)]
    assert run.cloud.channel_online_after_timeout.await_count == (
        5 if isinstance(failure, HikOpenApiTimeoutError) else 0
    )
    assert run.reader.state.hik_channel_online is None
