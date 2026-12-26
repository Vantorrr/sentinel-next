"""Hik-Connect for Teams OpenAPI (HCCGW) client.

Cloud listing and JPEG snapshots for Hikvision NVRs, with no recorder on the
same LAN as this process. Used automatically when ``HIK_APP_KEY`` and
``HIK_APP_SECRET`` are set. The email/password app client stays available for
accounts that do not have an OpenAPI key.

Verified calls (base ``https://hikcentralconnectru.com``):

* ``POST /api/hccgw/platform/v1/token/get``
* ``POST /api/hccgw/resource/v1/devices/get``
* ``POST /api/hccgw/resource/v1/areas/cameras/get``
* ``POST /api/hccgw/resource/v1/device/capturePic``

Later calls send ``Token: <accessToken>``. ``areaDomain`` from the token
response, when present, replaces the base URL. Tokens are cached and refreshed
before ``expireTime``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

import httpx
import redis.asyncio as redis
from loguru import logger

from sentinel.core.config import Settings, get_settings

TOKEN_PATH = "/api/hccgw/platform/v1/token/get"
DEVICES_PATH = "/api/hccgw/resource/v1/devices/get"
CAMERAS_PATH = "/api/hccgw/resource/v1/areas/cameras/get"
CAPTURE_PATH = "/api/hccgw/resource/v1/device/capturePic"
RECORDER_TURN_SECONDS = 2.5

TOKEN_EXPIRED_CODES = frozenset({"OPEN000006", "OPEN000007"})
DEVICE_TIMEOUT_CODE = "OPEN000555"
INVENTORY_TTL_SECONDS = 90
JPEG_MAGIC = b"\xff\xd8\xff"
HIKE_MAGIC = b"hike"
# Refresh this many seconds before expireTime so an in-flight capture still
# holds a live token. Teams tokens last about seven days.
TOKEN_REFRESH_SKEW_SECONDS = 120
DEFAULT_PAGE_SIZE = 100
MAX_PAGES = 100

ENCRYPTED_MESSAGE = (
    "Hik OpenAPI snapshot is encrypted. Stream encryption is enabled on the NVR, "
    "so the capture is not a JPEG (isEncrypted=1, or the bytes start with the "
    "'hike' header). Disable video encryption for this recorder in Hik-Connect "
    "for Teams or on the NVR, then capture again."
)
TIMEOUT_MESSAGE = (
    "Hik OpenAPI snapshot timed out (OPEN000555). The NVR did not answer in time. "
    "Confirm the recorder is online, the channel number is correct, and the "
    "device supports cloud capture."
)


class HikOpenApiError(Exception):
    """OpenAPI call failed. ``code`` is the platform errorCode or a local tag."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"Hik OpenAPI error [{code}]: {message}")


class HikOpenApiEncryptedError(HikOpenApiError):
    """Snapshot is stream-encrypted and cannot be used as a JPEG."""

    def __init__(self, message: str = ENCRYPTED_MESSAGE) -> None:
        super().__init__("ENCRYPTED", message)


class HikOpenApiTimeoutError(HikOpenApiError):
    """NVR did not answer capturePic (OPEN000555)."""

    def __init__(self, message: str = TIMEOUT_MESSAGE) -> None:
        super().__init__(DEVICE_TIMEOUT_CODE, message)


@dataclass
class HikOpenDevice:
    serial: str
    name: str
    online: bool
    device_id: str = ""
    device_type: str = ""
    version: str = ""
    category: str = ""


@dataclass
class HikOpenCamera:
    id: str
    name: str
    device_serial: str
    channel_no: int
    online: bool | None
    area_name: str = ""


def hik_openapi_configured(settings: Settings | None = None) -> bool:
    cfg = settings or get_settings()
    return bool(cfg.HIK_APP_KEY.strip() and cfg.HIK_APP_SECRET.strip())


def normalize_base_url(url: str) -> str:
    raw = (url or "").strip().rstrip("/")
    if not raw:
        return "https://hikcentralconnectru.com"
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    return raw


class RequestBudget:
    """One FIFO for all HCCGW requests, including discovery, refreshes and retries.

    Each reader only queues its next request after its previous one completes.
    The fair lock rotates through all due cameras without holding up other
    channels when an NVR is slow. The Redis lease paces all application workers.
    A presigned GET is to image storage, not to the HCCGW OpenAPI.
    """

    spacing_ms = 260  # less than four requests/s, leaving capacity for jitter

    def __init__(self, shared: redis.Redis | None = None, app_key: str = "") -> None:
        digest = hashlib.sha256(app_key.strip().encode()).hexdigest()[:32]
        self._slot = f"sentinel:hik:hccgw:slot:{digest}"
        self._shared = shared
        self._turn = asyncio.Lock()
        self._next = 0.0

    async def acquire(self) -> None:
        async with self._turn:
            remaining = self._next - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)
            if self._shared is not None:
                try:
                    while not await self._shared.set(
                        self._slot, "1", nx=True, px=self.spacing_ms
                    ):
                        await asyncio.sleep(0.05)
                except Exception as exc:
                    # Fail closed instead of multiplying the quota by worker count.
                    raise HikOpenApiError("QUOTA", "Нет связи с общей очередью Hik-Connect.") from exc
            self._next = time.monotonic() + self.spacing_ms / 1000

    async def aclose(self) -> None:
        if self._shared is not None:
            await self._shared.aclose()


class HikOpenApiClient:
    """Async HCCGW client. One instance per team per process."""

    def __init__(
        self,
        app_key: str,
        app_secret: str,
        base_url: str = "https://hikcentralconnectru.com",
        *,
        http: httpx.AsyncClient | None = None,
        now: Callable[[], float] | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
        refresh_skew_seconds: int = TOKEN_REFRESH_SKEW_SECONDS,
        max_pages: int = MAX_PAGES,
        budget: RequestBudget | None = None,
    ) -> None:
        self._app_key = app_key.strip()
        self._app_secret = app_secret.strip()
        self._base_url = normalize_base_url(base_url)
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0))
        self._owns_http = http is None
        self._now = now or time.time
        self._page_size = max(1, min(int(page_size), 500))
        self._refresh_skew = max(0, int(refresh_skew_seconds))
        self._max_pages = max(1, int(max_pages))
        self._access_token = ""
        self._expire_at: float | None = None
        self._user_id = ""
        self._lock = asyncio.Lock()
        self._inventory_lock = asyncio.Lock()
        self._inventory_until = 0.0
        self._inventory: dict[tuple[str, int], bool | None] = {}
        self._budget = budget or RequestBudget()
        # A recorder services all its channels. Stagger the capture commands
        # without letting one 30-second timeout starve the other channels.
        # Do not keep arbitrary serials supplied to the API in a permanent map.
        self._captures: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def user_id(self) -> str:
        return self._user_id

    @property
    def access_token(self) -> str:
        """Cached token. Empty until the first successful fetch. Do not log it."""
        return self._access_token

    def token_is_cached(self) -> bool:
        return self._token_is_fresh()

    async def aclose(self) -> None:
        await self._budget.aclose()
        if self._owns_http:
            await self._http.aclose()

    async def warmup(self) -> None:
        """Fetch a token once so a bad key shows up at startup."""
        await self._ensure_token()

    async def list_devices(self) -> list[HikOpenDevice]:
        rows = await self._paginate(DEVICES_PATH, {}, ("device", "devices", "list"))
        devices: list[HikOpenDevice] = []
        seen: set[str] = set()
        for row in rows:
            device = _parse_device(row)
            if device is None or device.serial in seen:
                continue
            seen.add(device.serial)
            devices.append(device)
        logger.info("Hik OpenAPI: {} devices", len(devices))
        return devices

    async def list_cameras(self) -> list[HikOpenCamera]:
        # areaID -1 plus includeSubArea 1 matches the published request example
        # and returns cameras in child areas, not only the root area.
        body_extra = {"filter": {"areaID": "-1", "includeSubArea": "1"}}
        rows = await self._paginate(
            CAMERAS_PATH,
            body_extra,
            ("camera", "cameras", "list"),
        )
        cameras: list[HikOpenCamera] = []
        seen: set[tuple[str, int, str]] = set()
        for row in rows:
            camera = _parse_camera(row)
            if camera is None:
                continue
            key = (camera.device_serial, camera.channel_no, camera.id)
            if key in seen:
                continue
            seen.add(key)
            cameras.append(camera)
        logger.info("Hik OpenAPI: {} cameras", len(cameras))
        return cameras

    async def channel_online_after_timeout(self, serial: str, channel: int) -> bool | None:
        """Check channel state after OPEN000555. Unknown is never evidence of offline."""
        async with self._inventory_lock:
            if self._now() >= self._inventory_until:
                # All concurrent timeouts share one paginated, rate-limited lookup.
                # Cache failures too, without carrying forward stale offline states.
                try:
                    cameras = await self.list_cameras()
                except Exception as exc:
                    logger.warning("Hik-Connect inventory unavailable: {}", type(exc).__name__)
                    cameras = []
                statuses: dict[tuple[str, int], bool | None] = {}
                for camera in cameras:
                    key = (camera.device_serial, camera.channel_no)
                    if key in statuses and statuses[key] != camera.online:
                        statuses[key] = None
                    else:
                        statuses[key] = camera.online
                self._inventory = statuses
                self._inventory_until = self._now() + INVENTORY_TTL_SECONDS
            return self._inventory.get((serial.strip(), channel))

    async def capture_snapshot(self, device_serial: str, channel_no: int = 1) -> bytes:
        """Download one live JPEG for an NVR channel.

        Raises:
            HikOpenApiEncryptedError: stream encryption (isEncrypted=1 or hike header).
            HikOpenApiTimeoutError: NVR timed out (OPEN000555).
            HikOpenApiError: any other failure, including a body that is not a JPEG.
        """
        serial = (device_serial or "").strip()
        if not serial or channel_no < 1:
            raise HikOpenApiError(
                "PARAM",
                "Snapshot needs a device serial and a channel number of 1 or greater.",
            )

        response = await self._request(
            "POST",
            CAPTURE_PATH,
            {"deviceSerial": serial, "channelNo": int(channel_no)},
        )
        # The signed JPEG is hosted separately. A slow download should never
        # hold the recorder queue, nor should it use another capture slot.
        return await self._snapshot_from_response(response, serial, int(channel_no))

    # ── Token ────────────────────────────────────────────────────────────────

    def _token_is_fresh(self) -> bool:
        if not self._access_token or self._expire_at is None:
            return False
        return float(self._now()) < (self._expire_at - self._refresh_skew)

    async def _ensure_token(self) -> None:
        if self._token_is_fresh():
            return
        async with self._lock:
            if self._token_is_fresh():
                return
            await self._fetch_token()

    def _invalidate_token(self) -> None:
        self._access_token = ""
        self._expire_at = None

    async def _fetch_token(self) -> None:
        await self._budget.acquire()
        url = f"{self._base_url}{TOKEN_PATH}"
        try:
            response = await self._http.post(
                url,
                json={"appKey": self._app_key, "secretKey": self._app_secret},
                headers={"Content-Type": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise HikOpenApiError(
                "NETWORK",
                "Could not reach Hik-Connect OpenAPI to fetch a token. "
                f"Check HIK_API_BASE_URL ({self._base_url}).",
            ) from exc

        payload = _json_object(response)
        _raise_for_payload(payload, response.status_code)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        token = str(data.get("accessToken") or "").strip()
        if not token:
            raise HikOpenApiError("TOKEN", "Token response did not include accessToken.")

        self._access_token = token
        self._user_id = str(data.get("userId") or "")
        self._expire_at = _expire_at_unix(data.get("expireTime"), now=float(self._now()))
        area = data.get("areaDomain")
        if isinstance(area, str) and area.strip():
            updated = normalize_base_url(area)
            if updated != self._base_url:
                logger.info("Hik OpenAPI areaDomain → {}", updated)
                self._base_url = updated
        logger.info(
            "Hik OpenAPI token cached user={} expires_at={}",
            self._user_id or "-",
            int(self._expire_at),
        )

    # ── HTTP ─────────────────────────────────────────────────────────────────

    @asynccontextmanager
    async def _command_slot(self, path: str, body: dict[str, Any]) -> AsyncIterator[None]:
        if path != CAPTURE_PATH:
            await self._budget.acquire()
            yield
            return

        turn = self._captures.setdefault(body["deviceSerial"].upper(), asyncio.Lock())
        await turn.acquire()
        held = True

        def finish_turn() -> None:
            nonlocal held
            if held:  # A late response must never release the next channel's turn.
                held = False
                turn.release()

        alarm = None
        try:
            await self._budget.acquire()
            # Start the clock only when the command can actually leave the
            # process. Keep awaiting the original request even after handoff.
            alarm = asyncio.get_running_loop().call_later(RECORDER_TURN_SECONDS, finish_turn)
            yield
        finally:
            if alarm is not None:
                alarm.cancel()
            finish_turn()

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any],
        *,
        allow_auth_retry: bool = True,
    ) -> httpx.Response:
        await self._ensure_token()
        try:
            async with self._command_slot(path, body):
                url = f"{self._base_url}{path}"
                headers = {
                    "Content-Type": "application/json",
                    "Token": self._access_token,
                }
                response = await self._http.request(method, url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise HikOpenApiError(
                "NETWORK",
                f"Hik OpenAPI request failed for {path}.",
            ) from exc

        raw = response.content or b""
        if raw.startswith((JPEG_MAGIC, HIKE_MAGIC)):
            return response

        if _looks_like_json(response) or response.status_code >= 400:
            payload = _json_object(response, allow_empty=response.status_code < 400)
            code = _error_code(payload)
            if allow_auth_retry and code in TOKEN_EXPIRED_CODES:
                logger.info("Hik OpenAPI token rejected ({}), refreshing", code)
                if headers["Token"] == self._access_token:
                    self._invalidate_token()
                await self._ensure_token()
                return await self._request(method, path, body, allow_auth_retry=False)
            if response.status_code >= 400 or (code and code != "0"):
                _raise_for_payload(payload, response.status_code)
        return response

    async def _paginate(
        self,
        path: str,
        extra: dict[str, Any],
        item_keys: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        page = 1
        while page <= self._max_pages:
            body: dict[str, Any] = {
                "pageIndex": page,
                "pageSize": self._page_size,
                **extra,
            }
            response = await self._request("POST", path, body)
            payload = _json_object(response)
            _raise_for_payload(payload, response.status_code)
            data = payload.get("data")
            batch, total = _page_items(data, item_keys)
            fresh = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                marker = json.dumps(item, sort_keys=True, default=str)
                if marker in seen:
                    continue
                seen.add(marker)
                collected.append(item)
                fresh += 1
            if fresh == 0 or len(batch) < self._page_size:
                break
            if total is not None and len(collected) >= total:
                break
            page += 1
        return collected

    async def _snapshot_from_response(
        self,
        response: httpx.Response,
        serial: str,
        channel_no: int,
    ) -> bytes:
        raw = response.content or b""
        if raw.startswith(HIKE_MAGIC):
            self._log_encrypted(serial, channel_no, flag=False)
            raise HikOpenApiEncryptedError()
        if raw.startswith(JPEG_MAGIC):
            return raw

        payload = _json_object(response)
        code = _error_code(payload)
        if code == DEVICE_TIMEOUT_CODE:
            message = _error_message(payload) or TIMEOUT_MESSAGE
            if DEVICE_TIMEOUT_CODE not in message:
                message = f"{TIMEOUT_MESSAGE} Platform message: {message}"
            logger.warning(
                "Hik OpenAPI snapshot timeout serial={} channel={}",
                serial,
                channel_no,
            )
            raise HikOpenApiTimeoutError(message)
        if code and code != "0":
            _raise_for_payload(payload, response.status_code)

        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if _is_encrypted(payload):
            self._log_encrypted(serial, channel_no, flag=True)
            raise HikOpenApiEncryptedError()

        inline = _inline_image_bytes(data)
        if inline is not None:
            return _require_jpeg(inline, serial, channel_no)

        url = _capture_url(data)
        if not url:
            raise HikOpenApiError(
                "NO_SNAPSHOT",
                f"Hik OpenAPI capture for {serial} channel {channel_no} "
                "succeeded without a picture URL or JPEG bytes.",
            )
        downloaded = await self._download(url)
        return _require_jpeg(downloaded, serial, channel_no)

    async def _download(self, url: str) -> bytes:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise HikOpenApiError(
                "SNAPSHOT_URL",
                "Hik OpenAPI returned a snapshot URL that is not http(s).",
            )
        # A temporary storage error does not require another NVR command.
        # Bound both downloads, never forward the Token or log the signed URL.
        for attempt in range(2):
            try:
                async with asyncio.timeout(7):
                    response = await self._http.get(url)
            except (httpx.HTTPError, TimeoutError) as exc:
                if attempt:
                    raise HikOpenApiError("DOWNLOAD", "Could not download the snapshot.") from exc
            else:
                if response.status_code < 400:
                    return response.content or b""
                if attempt or response.status_code not in (408, 500, 502, 503, 504):
                    raise HikOpenApiError("DOWNLOAD", f"Snapshot download returned HTTP {response.status_code}.")
            await asyncio.sleep(.35)
        raise HikOpenApiError("DOWNLOAD", "Could not download the snapshot.")

    @staticmethod
    def _log_encrypted(serial: str, channel_no: int, *, flag: bool) -> None:
        logger.warning(
            "Hik OpenAPI snapshot encrypted serial={} channel={} isEncrypted={}",
            serial,
            channel_no,
            1 if flag else 0,
        )


def _parse_device(row: dict[str, Any]) -> HikOpenDevice | None:
    serial = str(row.get("serialNo") or row.get("deviceSerial") or "").strip()
    if not serial:
        return None
    name = str(row.get("name") or row.get("deviceName") or serial).strip() or serial
    online_raw = row.get("onlineStatus", row.get("online"))
    return HikOpenDevice(
        serial=serial,
        name=name,
        online=_as_online(online_raw),
        device_id=str(row.get("id") or row.get("deviceId") or ""),
        device_type=str(row.get("type") or row.get("deviceType") or ""),
        version=str(row.get("version") or ""),
        category=str(row.get("category") or ""),
    )


def _parse_camera(row: dict[str, Any]) -> HikOpenCamera | None:
    device = row.get("device") if isinstance(row.get("device"), dict) else {}
    dev_info = device.get("devInfo") if isinstance(device.get("devInfo"), dict) else {}
    if not dev_info and isinstance(device.get("deviceInfo"), dict):
        dev_info = device["deviceInfo"]
    channel_info = device.get("channelInfo") if isinstance(device.get("channelInfo"), dict) else {}
    serial = str(
        dev_info.get("serialNo")
        or device.get("serialNo")
        or device.get("deviceSerial")
        or row.get("deviceSerial")
        or row.get("deviceSerialNo")
        or row.get("serialNo")
        or ""
    ).strip()
    channel_raw = channel_info.get("no", channel_info.get("channelNo"))
    if channel_raw is None:
        channel_raw = row.get("channelNo", row.get("channel"))
    channel = _as_int(channel_raw, default=0)
    if not serial or channel < 1:
        return None
    name = str(row.get("name") or row.get("cameraName") or "").strip()
    if not name:
        name = f"{serial} CH{channel}"
    area = row.get("area") if isinstance(row.get("area"), dict) else {}
    online_raw = row.get("onlineStatus", row.get("online", row.get("status")))
    camera_id = str(row.get("id") or row.get("cameraId") or f"{serial}-ch{channel}")
    return HikOpenCamera(
        id=camera_id,
        name=name,
        device_serial=serial,
        channel_no=channel,
        online=_channel_online(online_raw),
        area_name=str(area.get("name") or ""),
    )


def _channel_online(value: Any) -> bool | None:
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        status = value.strip().lower()
        if status in {"1", "online", "true"}:
            return True
        if status in {"0", "offline", "false"}:
            return False
    return None


def _as_online(value: Any) -> bool:
    return _channel_online(value) is True


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _expire_at_unix(raw: Any, *, now: float) -> float:
    """``expireTime`` is a unix timestamp (seconds in the published example).

    Millisecond timestamps and short durations (seconds from now) are accepted
    so a platform that returns either form still refreshes before expiry.
    """
    if isinstance(raw, str):
        raw = raw.strip()
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("Hik OpenAPI expireTime missing; refreshing token within an hour")
        return now + 3600
    if value >= 10**12:
        return value / 1000.0
    if value >= 10**9:
        return value
    if value <= 0:
        return now + 3600
    return now + value


def _error_code(payload: dict[str, Any]) -> str:
    raw = payload.get("errorCode")
    if raw is None:
        return ""
    return str(raw).strip()


def _error_message(payload: dict[str, Any]) -> str:
    for key in ("errorMsg", "message", "msg"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    data = payload.get("data")
    if isinstance(data, dict):
        nested = _error_message(data)
        if nested:
            return nested
    return ""


def _raise_for_payload(payload: dict[str, Any], status_code: int) -> None:
    code = _error_code(payload) or (str(status_code) if status_code >= 400 else "")
    if not code or code == "0":
        if status_code >= 400:
            raise HikOpenApiError(
                str(status_code),
                f"Hik OpenAPI returned HTTP {status_code}.",
            )
        return
    if code == DEVICE_TIMEOUT_CODE:
        message = _error_message(payload) or TIMEOUT_MESSAGE
        if DEVICE_TIMEOUT_CODE not in message:
            message = f"{TIMEOUT_MESSAGE} Platform message: {message}"
        raise HikOpenApiTimeoutError(message)
    detail = _error_message(payload)
    if code == "OPEN000001":
        detail = detail or ("HIK_APP_KEY was rejected. Check the app key in Hik-Connect for Teams.")
    elif code == "OPEN000002":
        detail = detail or (
            "HIK_APP_SECRET was rejected. Check the app secret in Hik-Connect for Teams."
        )
    elif code == "OPEN000554":
        detail = detail or (
            "The NVR is offline. Power it on and confirm it is connected to Hik-Connect."
        )
    elif not detail:
        detail = f"Hik OpenAPI returned errorCode {code}."
    raise HikOpenApiError(code, detail)


def _looks_like_json(response: httpx.Response) -> bool:
    ctype = (response.headers.get("content-type") or "").lower()
    if "json" in ctype:
        return True
    body = response.content or b""
    stripped = body.lstrip()
    return stripped.startswith((b"{", b"["))


def _json_object(response: httpx.Response, *, allow_empty: bool = False) -> dict[str, Any]:
    raw = response.content or b""
    if not raw.strip():
        if allow_empty:
            return {}
        raise HikOpenApiError(
            str(response.status_code or "EMPTY"),
            "Hik OpenAPI returned an empty body.",
        )
    try:
        parsed = response.json()
    except json.JSONDecodeError as exc:
        raise HikOpenApiError(
            "BAD_RESPONSE",
            f"Hik OpenAPI returned a non-JSON body (HTTP {response.status_code}).",
        ) from exc
    if not isinstance(parsed, dict):
        raise HikOpenApiError(
            "BAD_RESPONSE",
            "Hik OpenAPI returned a JSON value that is not an object.",
        )
    return parsed


def _page_items(
    data: Any,
    keys: tuple[str, ...],
) -> tuple[list[Any], int | None]:
    if isinstance(data, list):
        return data, None
    if not isinstance(data, dict):
        return [], 0
    batch: list[Any] = []
    for key in keys:
        value = data.get(key)
        if isinstance(value, list):
            batch = value
            break
    total_raw = data.get("totalCount", data.get("total"))
    if total_raw is None or str(total_raw).strip() == "":
        return batch, None
    try:
        return batch, int(total_raw)
    except (TypeError, ValueError):
        return batch, None


def _is_encrypted(payload: dict[str, Any]) -> bool:
    sources: list[dict[str, Any]] = [payload]
    data = payload.get("data")
    if isinstance(data, dict):
        sources.append(data)
    for source in sources:
        if "isEncrypted" not in source:
            continue
        if _as_int(source.get("isEncrypted"), default=0) == 1:
            return True
    return False


def _capture_url(data: dict[str, Any]) -> str:
    for key in ("captureUrl", "picUrl", "pictureUrl", "url"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _inline_image_bytes(data: dict[str, Any]) -> bytes | None:
    for key in ("picData", "pictureData", "imageData", "captureData", "img"):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        decoded = _decode_image(value)
        if decoded:
            return decoded
    return None


def _decode_image(value: str) -> bytes | None:
    raw = value.strip()
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    try:
        return base64.b64decode(raw, validate=False)
    except (ValueError, TypeError):
        return None


def _require_jpeg(body: bytes, serial: str, channel_no: int) -> bytes:
    if body.startswith(HIKE_MAGIC):
        logger.warning(
            "Hik OpenAPI snapshot encrypted serial={} channel={} bytes={}",
            serial,
            channel_no,
            len(body),
        )
        raise HikOpenApiEncryptedError()
    if body.startswith(JPEG_MAGIC):
        logger.debug(
            "Hik OpenAPI snapshot OK serial={} channel={} bytes={}",
            serial,
            channel_no,
            len(body),
        )
        return body
    header = body[:8].hex()
    raise HikOpenApiError(
        "NOT_JPEG",
        f"Snapshot for {serial} channel {channel_no} is not a JPEG "
        f"({len(body)} bytes, header {header or 'empty'}). "
        "A live capture starts with ffd8ff. If the NVR encrypts the stream, "
        "disable video encryption and try again.",
    )


DEFAULT_TEAM = "waithaispa"
_clients: dict[str, HikOpenApiClient] = {}


@lru_cache(maxsize=1)
def configured_teams() -> dict[str, tuple[str, str, str]]:
    """Only operator-provisioned accounts. No client-supplied keys or URLs."""
    cfg = get_settings()
    teams = {}
    if hik_openapi_configured(cfg):
        teams[DEFAULT_TEAM] = (cfg.HIK_APP_KEY.strip(), cfg.HIK_APP_SECRET.strip(), cfg.HIK_API_BASE_URL)
    try:
        extra = json.loads(cfg.HIK_TEAMS_JSON or "{}")
        if not isinstance(extra, dict):
            raise ValueError
        for team, data in extra.items():
            if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", team)
                    or team == DEFAULT_TEAM or not isinstance(data, dict)):
                raise ValueError
            key, secret = data["app_key"].strip(), data["app_secret"].strip()
            base_url = normalize_base_url(data.get("base_url", cfg.HIK_API_BASE_URL))
            if not key or not secret or not base_url.startswith("https://"):
                raise ValueError
            if any(info[0] == key for info in teams.values()):
                raise ValueError
            teams[team] = (key, secret, base_url)
    except (AttributeError, TypeError, ValueError, KeyError):
        logger.error("Invalid HIK_TEAMS_JSON, ignoring extra Hik-Connect teams")
        return {k: v for k, v in teams.items() if k == DEFAULT_TEAM}
    return teams


def get_hik_openapi_client(team: str = DEFAULT_TEAM) -> HikOpenApiClient | None:
    return _clients.get(team)


def get_or_create_hik_openapi_client(team: str = DEFAULT_TEAM) -> HikOpenApiClient | None:
    if team in _clients:
        return _clients[team]
    credentials = configured_teams().get(team)
    if not credentials:
        return None
    key, secret, base_url = credentials
    shared = redis.from_url(get_settings().REDIS_URL, socket_connect_timeout=2, socket_timeout=2)
    client = HikOpenApiClient(key, secret, base_url, budget=RequestBudget(shared, key))
    _clients[team] = client
    logger.info("Hik OpenAPI client ready for team {}", team)
    return client


def bind_hik_openapi_client(client: HikOpenApiClient | None) -> None:
    """Test hook and explicit replacement. Does not close the previous client."""
    if client:
        _clients[DEFAULT_TEAM] = client
    else:
        _clients.pop(DEFAULT_TEAM, None)


async def aclose_hik_openapi_client() -> None:
    clients = list(_clients.values())
    _clients.clear()
    await asyncio.gather(*(client.aclose() for client in clients))
