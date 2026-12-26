"""
Camera source abstraction.

Supports:
  - Hik-Connect for Teams JPEG polling
  - RTSP streams (IP cameras)
  - Local webcam (index or /dev/video*)
  - File/URL (for testing)
  - DEMO mode: generates synthetic noise frames so the pipeline runs
    without any physical camera attached.

Reconnect strategy: exponential backoff from BASE_DELAY up to MAX_DELAY,
reset to base on successful streaming. The reader NEVER raises — it loops
forever, making each camera self-healing.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import AsyncIterator

import cv2
import numpy as np
from loguru import logger

from sentinel.core.config import get_settings
from sentinel.pipeline.stream_target import StreamState, redact_text
from sentinel.services.hikconnect.openapi import (
    HikOpenApiError,
    get_or_create_hik_openapi_client,
)

cfg = get_settings()

_RETRY_SECONDS = (3, 6, 12, 20, 30)
_SNAPSHOT_ERRORS = {
    "OPEN000556": "Hik-Connect не смог получить снимок с регистратора",
    "NETWORK": "Не удалось связаться с Hik-Connect",
    "DOWNLOAD": "Не удалось скачать снимок из Hik-Connect",
    "QUOTA": "Недоступна общая очередь Hik-Connect",
    "NO_SNAPSHOT": "Hik-Connect не вернул ссылку на снимок",
    "SNAPSHOT_URL": "Hik-Connect вернул некорректную ссылку на снимок",
    "BAD_RESPONSE": "Некорректный ответ Hik-Connect",
    "EMPTY": "Пустой ответ Hik-Connect",
    "NOT_JPEG": "Камера вернула повреждённый снимок",
    "STALE": "Камера повторяет прежний снимок",
}
_PERSISTENT_ERRORS = {
    "OPEN000555": ("timeout", "OPEN000555 — регистратор не ответил вовремя"),
    "OPEN000554": ("offline", "OPEN000554 — регистратор не в сети по данным Hik-Connect"),
    "OFFLINE": ("offline", "Канал не в сети по данным Hik-Connect"),
    "ENCRYPTED": ("encrypted", "Снимок зашифрован регистратором"),
    "TOKEN": ("offline", "Не удалось авторизоваться в Hik-Connect"),
    "PARAM": ("offline", "Проверьте параметры канала Hik-Connect"),
}
_TOKEN_ERRORS = {"OPEN000001", "OPEN000002", "OPEN000006", "OPEN000007", "401", "403"}


def _snapshot_code(exc: Exception) -> str:
    """Keep known local tags, HTTP status and HCCGW codes. Never echo a provider payload."""
    if not isinstance(exc, HikOpenApiError):
        return "UNKNOWN"
    code = str(exc.code)
    if code in _SNAPSHOT_ERRORS or code in _PERSISTENT_ERRORS:
        return code
    return code if re.fullmatch(r"OPEN[0-9]{6}|[45][0-9]{2}", code) else "UNKNOWN"


def demo_disabled(url: str, source_type: str = "stream") -> bool:
    """Persisted rows and direct camera creation must obey the same opt-in."""
    return not cfg.DEMO_MODE and (
        url.strip().casefold() == "demo" or source_type == "demo"
    )


class CameraStatus(StrEnum):
    CONNECTING = "connecting"
    ONLINE = "online"
    OFFLINE = "offline"
    DEMO = "demo"


@dataclass
class CameraConfig:
    id: str
    url: str                          # rtsp://... | "0" | /dev/video0 | file.mp4 | "demo"
    location_id: str = "default"
    name: str = ""
    tenant_id: str = "legacy"
    zone_polygons: list[list[tuple[int, int]]] = field(default_factory=list)
    fps_capture: int = 30
    fps_inference: int = 10
    enabled: bool = True
    source_type: str = "stream"
    hik_team: str = "waithaispa"
    hik_serial: str | None = None
    hik_channel: int | None = None
    poll_interval_sec: int = 5

    @property
    def snapshots(self) -> bool:
        return self.source_type == "hikconnect_openapi"


@dataclass
class CameraFrame:
    camera_id: str
    location_id: str
    frame_id: int
    timestamp_ms: int
    image: np.ndarray  # BGR HxWx3
    is_demo: bool = False
    jpeg: bytes | None = None
    snapshot_gap: bool = False


class CameraReader:
    """
    Async generator → CameraFrame.

    Never raises. On any failure, waits with exponential backoff and retries.
    """

    def __init__(self, config: CameraConfig, state: StreamState | None = None) -> None:
        self.config = config
        self.state = state or StreamState(status="connecting")
        self.status = CameraStatus.CONNECTING
        self._frame_counter = 0
        self._preview_due = 0.0
        self._drop_ratio = max(1, config.fps_capture // max(1, config.fps_inference))
        self._reconnect_delay = cfg.CAMERA_RECONNECT_BASE_DELAY
        self.on_snapshot_gap: Callable[[], None] | None = None

    def _note_frame(self, *, demo: bool) -> None:
        from datetime import datetime, timezone

        self.state.frames_received += 1
        self.state.last_frame_at = datetime.now(timezone.utc).isoformat()
        self.state.last_error = ""
        self.state.hik_channel_online = None
        self.state.status = "demo" if demo else "online"
        self.status = CameraStatus.DEMO if demo else CameraStatus.ONLINE
        if self.state.frames_received == 1:
            logger.success(
                "📷 [CAM {}] first frame ({})",
                self.config.id,
                self.state.status,
            )

    def _note_offline(self, exc: Exception) -> None:
        message = redact_text(str(exc))[:300]
        self.state.status = "offline"
        self.state.last_error = message
        self.status = CameraStatus.OFFLINE
        logger.warning(
            "📷 [CAM {}] offline — {}. Retry in {:.0f}s",
            self.config.id,
            message,
            self._reconnect_delay,
        )

    # ── Public API ─────────────────────────────────────────────────────────────

    async def stream(self) -> AsyncIterator[CameraFrame]:
        """Infinite generator. Reconnects on failure."""
        if demo_disabled(self.config.url, self.config.source_type):
            self.state.status = "offline"
            self.state.last_error = "Демонстрационные камеры отключены"
            self.status = CameraStatus.OFFLINE
            return
        if self.config.snapshots:
            async for frame in self._snapshot_stream():
                yield frame
            return
        url = self.config.url.strip()

        if url.casefold() == "demo":
            async for frame in self._demo_stream():
                yield frame
            return

        while True:
            try:
                async for frame in self._try_open(url):
                    self._reconnect_delay = cfg.CAMERA_RECONNECT_BASE_DELAY
                    if time.monotonic() >= self._preview_due:
                        self._preview_due = time.monotonic() + 5
                        ok, preview = await asyncio.to_thread(cv2.imencode, ".jpg", frame.image)
                        if ok:
                            frame.jpeg = preview.tobytes()
                            self.state.latest_jpeg = frame.jpeg
                            self.state.latest_jpeg_at = self.state.last_frame_at
                            self.state.frame_height, self.state.frame_width = frame.image.shape[:2]
                    yield frame
            except Exception as exc:
                self._note_offline(exc)
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2,
                    cfg.CAMERA_RECONNECT_MAX_DELAY,
                )

    # ── Internal ───────────────────────────────────────────────────────────────

    async def _snapshot_stream(self) -> AsyncIterator[CameraFrame]:
        """One outstanding capture per camera. Health never advances on failed frames."""
        config = self.config
        short_failures = long_failures = 0
        last_good: float | None = None
        reported: str | None = None
        # A recorder can cycle through cached frames. Compare exact JPEG bytes
        # only (a static scene is valid), retaining no additional photos.
        recent: deque[bytes] = deque(maxlen=4)
        if self.state.latest_jpeg is not None:
            recent.append(hashlib.sha256(self.state.latest_jpeg).digest())
        while True:
            started = time.monotonic()
            cloud = None
            try:
                cloud = get_or_create_hik_openapi_client(config.hik_team)
                if not cloud or not config.hik_serial or not config.hik_channel:
                    raise HikOpenApiError("TOKEN", "Не настроено подключение Hik-Connect")
                jpeg = await cloud.capture_snapshot(config.hik_serial, config.hik_channel)
                fingerprint = hashlib.sha256(jpeg).digest()
                if fingerprint in recent:
                    raise HikOpenApiError("STALE", "Нет нового кадра")
                image = await asyncio.to_thread(
                    cv2.imdecode, np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR
                )
                if image is None:
                    raise HikOpenApiError("NOT_JPEG", "Не удалось декодировать JPEG")
            except Exception as exc:
                raw_code = _snapshot_code(exc)
                code = "TOKEN" if raw_code in _TOKEN_ERRORS else raw_code
                self.state.hik_channel_online = None
                persistent = _PERSISTENT_ERRORS.get(code)
                # Undecodable bytes following an encryption error are not a
                # reason to speed up polling of a known unusable stream.
                if code == "NOT_JPEG" and reported in {"ENCRYPTED", "NOT_JPEG"}:
                    persistent = ("offline", _SNAPSHOT_ERRORS[code])
                if code == "OPEN000555" and config.hik_serial and config.hik_channel:
                    check = getattr(cloud, "channel_online_after_timeout", None)
                    online = await check(config.hik_serial, config.hik_channel) if check else None
                    if online is False:
                        self.state.hik_channel_online = False
                        code = "OFFLINE"
                        persistent = ("offline", f"По данным Hik-Connect канал №{config.hik_channel} не в сети")
                    elif online is True:
                        self.state.hik_channel_online = True
                        persistent = (
                            "timeout",
                            f"OPEN000555 — канал №{config.hik_channel} числится онлайн в "
                            "Hik-Connect, но регистратор не ответил на запрос снимка вовремя"
                        )
                now = time.monotonic()
                if persistent:
                    short_failures = 0
                    delay = min(300, 60 * 2 ** min(long_failures, 3))
                    long_failures += 1
                    status, error = persistent
                    incident = code
                else:
                    long_failures = 0
                    delay = _RETRY_SECONDS[min(short_failures, len(_RETRY_SECONDS) - 1)]
                    # OPEN000556 can arrive after a lengthy device wait despite
                    # the channel being online. Rejoin the recorder FIFO promptly.
                    if code == "OPEN000556":
                        delay = min(delay, max(5, config.poll_interval_sec))
                    short_failures += 1
                    expired = last_good is not None and now - last_good > 30
                    degraded = reported is not None or expired or short_failures >= 3
                    # A missing response does not prove that the channel is offline.
                    status = "timeout" if degraded else ("online" if last_good is not None else "connecting")
                    detail = _SNAPSHOT_ERRORS.get(code, "Не удалось получить снимок из Hik-Connect")
                    error = f"{code} — {detail}"
                    # A changing transport error during a single outage is one incident.
                    incident = reported or ("TRANSIENT" if degraded else None)
                if incident:
                    self.status = CameraStatus.OFFLINE
                    self.state.last_analysis_ms = None
                self.state.status, self.state.last_error = status, error
                self.state.retry_at = now + delay
                logger.warning(
                    "Camera {}: snapshot failed, code={} type={} status={} retry={}s",
                    config.id, raw_code, type(exc.__cause__ or exc).__name__, status, delay,
                )
                if incident and incident != reported:
                    if not reported and self.on_snapshot_gap:
                        self.on_snapshot_gap()
                    reported = incident
                    await self._report_health(code)
                await asyncio.sleep(delay)
                continue

            interrupted = short_failures > 0 or long_failures > 0
            short_failures = long_failures = 0
            last_good = time.monotonic()
            self.state.retry_at = 0
            recent.append(fingerprint)
            self.state.latest_jpeg = jpeg
            self.state.frame_height, self.state.frame_width = image.shape[:2]
            self._frame_counter += 1
            self._note_frame(demo=False)
            self.state.latest_jpeg_at = self.state.last_frame_at
            frame = CameraFrame(
                camera_id=config.id, location_id=config.location_id,
                frame_id=self._frame_counter, timestamp_ms=int(time.time() * 1000),
                image=image, jpeg=jpeg, snapshot_gap=interrupted,
            )
            if reported or self.state.frames_received == 1:
                await self._report_health(None, recovery=reported is not None)
            reported = None
            yield frame
            await asyncio.sleep(max(0, started + max(3, config.poll_interval_sec) - time.monotonic()))

    async def _report_health(self, code: str | None, *, recovery: bool = True) -> None:
        from sentinel.core.events import EventBus, EventType, SentinelEvent

        config = self.config
        try:
            await EventBus.get().publish(SentinelEvent(
                type=EventType.CAMERA_OFFLINE if code else EventType.CAMERA_ONLINE,
                camera_id=config.id, location_id=config.location_id, tenant_id=config.tenant_id,
                payload={"name": config.name, "status": self.state.status, "code": code,
                         "frames_received": self.state.frames_received},
            ))
            if not recovery:
                return
            from sentinel.services.notifications.telegram import camera_health

            await camera_health(config.tenant_id, config.id, self.state.status, code)
        except Exception as exc:
            logger.warning("Camera {} notification failed: {}", config.id, type(exc).__name__)

    async def _try_open(self, url: str) -> AsyncIterator[CameraFrame]:
        """Try PyAV first, fallback to OpenCV."""
        try:
            async for frame in self._read_pyav(url):
                yield frame
            return
        except ImportError:
            pass  # av not installed
        except Exception as exc:
            logger.debug("📷 [CAM {}] PyAV failed ({}), trying OpenCV", self.config.id, exc)

        async for frame in self._read_opencv(url):
            yield frame

    async def _read_pyav(self, url: str) -> AsyncIterator[CameraFrame]:
        import av  # lazy import — optional dep

        options: dict[str, str] = {}
        if url.startswith("rtsp"):
            options = {
                "rtsp_transport": "tcp",
                "stimeout": "10000000",  # 10s connection timeout (Hikvision can be slow)
                "fflags": "nobuffer",
                "flags": "low_delay",
                "allowed_media_types": "video",
                "reorder_queue_size": "0",
            }

        container = av.open(url, options=options)
        video_stream = container.streams.video[0]
        video_stream.thread_type = "AUTO"

        loop = asyncio.get_event_loop()
        frame_idx = 0

        try:
            for packet in container.demux(video_stream):
                for av_frame in packet.decode():
                    frame_idx += 1
                    if frame_idx % self._drop_ratio != 0:
                        continue

                    image = await loop.run_in_executor(
                        None, lambda f=av_frame: f.to_ndarray(format="bgr24")
                    )
                    self._frame_counter += 1
                    self._note_frame(demo=False)
                    yield CameraFrame(
                        camera_id=self.config.id,
                        location_id=self.config.location_id,
                        frame_id=self._frame_counter,
                        timestamp_ms=int(time.time() * 1000),
                        image=image,
                    )
                    await asyncio.sleep(0)
        finally:
            container.close()

    async def _read_opencv(self, url: str) -> AsyncIterator[CameraFrame]:
        src: str | int = int(url) if url.isdigit() else url

        if isinstance(src, str) and src.startswith("rtsp"):
            cap = cv2.VideoCapture(src, cv2.CAP_FFMPEG)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        else:
            cap = cv2.VideoCapture(src)  # type: ignore[call-arg]

        if not cap.isOpened():
            raise RuntimeError(f"OpenCV cannot open: {redact_text(url)}")

        loop = asyncio.get_event_loop()
        frame_idx = 0
        interval = 1.0 / max(1, self.config.fps_inference)

        try:
            while True:
                t0 = time.monotonic()
                ret, image = await loop.run_in_executor(None, cap.read)
                if not ret:
                    raise RuntimeError("cap.read() returned False — stream ended or disconnected")

                frame_idx += 1
                if frame_idx % self._drop_ratio != 0:
                    continue

                self._frame_counter += 1
                self._note_frame(demo=False)
                yield CameraFrame(
                    camera_id=self.config.id,
                    location_id=self.config.location_id,
                    frame_id=self._frame_counter,
                    timestamp_ms=int(time.time() * 1000),
                    image=image,
                )
                elapsed = time.monotonic() - t0
                await asyncio.sleep(max(0, interval - elapsed))
        finally:
            cap.release()

    async def _demo_stream(self) -> AsyncIterator[CameraFrame]:
        """
        Generates synthetic 640x480 BGR frames at fps_inference rate.
        Useful for local development without a real camera.
        """
        interval = 1.0 / max(1, self.config.fps_inference)
        rng = np.random.default_rng(42)

        while cfg.DEMO_MODE:
            t0 = time.monotonic()
            # Dark grey frame with noise + timestamp watermark
            frame = (rng.integers(20, 40, (480, 640, 3)) ).astype(np.uint8)
            ts = time.strftime("%H:%M:%S")
            cv2.putText(frame, f"DEMO | {self.config.id} | {ts}", (10, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 200, 200), 1)

            self._frame_counter += 1
            self._note_frame(demo=True)
            yield CameraFrame(
                camera_id=self.config.id,
                location_id=self.config.location_id,
                frame_id=self._frame_counter,
                timestamp_ms=int(time.time() * 1000),
                image=frame,
                is_demo=True,
            )
            elapsed = time.monotonic() - t0
            await asyncio.sleep(max(0, interval - elapsed))
