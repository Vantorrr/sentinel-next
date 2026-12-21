"""Hik-Connect for Teams OpenAPI: token cache, lists, and JPEG snapshots."""

from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest
from fastapi import HTTPException

from sentinel.api.routes import hikconnect as hik_routes
from sentinel.core.auth import TenantContext
from sentinel.core.config import Settings
from sentinel.services.hikconnect.openapi import (
    DEVICE_TIMEOUT_CODE,
    ENCRYPTED_MESSAGE,
    HikOpenApiClient,
    HikOpenApiEncryptedError,
    HikOpenApiError,
    HikOpenApiTimeoutError,
    HikOpenCamera,
    HikOpenDevice,
    aclose_hik_openapi_client,
    bind_hik_openapi_client,
    get_hik_openapi_client,
    hik_openapi_configured,
    normalize_base_url,
)

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
HIKE = b"hike" + b"\x01" * 16
SECRET = "sk-do-not-log"
APP_KEY = "ak-test"


def _json(payload: dict, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload)


def _token_body(
    token: str = "token-1",
    expire: int | float = 1_800_000_000,
    area: str = "https://area.example",
) -> dict:
    return {
        "errorCode": "0",
        "data": {
            "accessToken": token,
            "expireTime": expire,
            "userId": "user-1",
            "areaDomain": area,
        },
    }


class Clock:
    def __init__(self, start: float) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def _client(
    handler,
    *,
    clock: Clock | None = None,
    page_size: int = 100,
    skew: int = 120,
    max_pages: int = 100,
    base_url: str = "https://hikcentralconnectru.com",
) -> tuple[HikOpenApiClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = HikOpenApiClient(
        APP_KEY,
        SECRET,
        base_url,
        http=http,
        now=clock,
        page_size=page_size,
        refresh_skew_seconds=skew,
        max_pages=max_pages,
    )
    return client, http


def _body(request: httpx.Request) -> dict:
    return json.loads(request.content.decode())


class _Rows:
    """Stand-in for the scalar result of a snapshot ownership query."""

    def __init__(self, rows: list[object]) -> None:
        self._rows = rows
        self._visible = list(rows)

    async def execute(self, statement: object) -> _Rows:
        self._visible = _rows_for_serial(self._rows, statement)
        return self

    def scalars(self) -> _Rows:
        return self

    def all(self) -> list[object]:
        return self._visible


def _rows_for_serial(rows: list[object], statement: object) -> list[object]:
    """Keep rows whose serial equals the bound lookup, when the row has one."""
    serial = ""
    compile_sql = getattr(statement, "compile", None)
    if compile_sql is not None:
        try:
            params = compile_sql().params
        except Exception:
            params = {}
        for value in params.values():
            if isinstance(value, str):
                serial = value
                break
    if not serial:
        return rows
    matched: list[object] = []
    for row in rows:
        owned = getattr(row, "serial", None)
        if owned is None or owned == serial:
            matched.append(row)
    return matched


class _Owned:
    def __init__(
        self,
        tenant_id: str,
        serial: str = "SER",
        ezviz_channel: int = 1,
    ) -> None:
        self.tenant_id = tenant_id
        self.serial = serial
        self.ezviz_channel = ezviz_channel


@pytest.fixture(autouse=True)
def _reset_singleton():
    bind_hik_openapi_client(None)
    yield
    bind_hik_openapi_client(None)


def test_settings_flag_and_base_url(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HIK_APP_KEY", raising=False)
    monkeypatch.delenv("HIK_APP_SECRET", raising=False)
    monkeypatch.delenv("HIK_API_BASE_URL", raising=False)
    blank = Settings(_env_file=None)
    assert blank.HIK_API_BASE_URL == "https://hikcentralconnectru.com"
    assert hik_openapi_configured(blank) is False

    partial = Settings(HIK_APP_KEY="  ", HIK_APP_SECRET="secret", _env_file=None)
    assert hik_openapi_configured(partial) is False

    ready = Settings(HIK_APP_KEY="app-key", HIK_APP_SECRET="app-secret", _env_file=None)
    assert hik_openapi_configured(ready) is True
    assert normalize_base_url("hikcentralconnectru.com/") == "https://hikcentralconnectru.com"
    assert normalize_base_url("https://area.example/") == "https://area.example"


@pytest.mark.asyncio
async def test_token_is_cached_then_refreshed_before_expiry():
    clock = Clock(1_700_000_000)
    tokens: list[str] = []
    device_tokens: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            assert "token" not in {name.lower() for name in request.headers}
            sent = _body(request)
            assert sent == {"appKey": APP_KEY, "secretKey": SECRET}
            seq = len(tokens) + 1
            # The first token uses the configured host. Later refreshes follow areaDomain.
            expected_host = "hikcentralconnectru.com" if seq == 1 else "area.example"
            assert request.url.host == expected_host
            token = f"token-{seq}"
            tokens.append(token)
            # Absolute unix seconds, still inside the original host.
            return _json(_token_body(token, expire=clock.now + 300, area="https://area.example"))
        assert request.url.host == "area.example"
        device_tokens.append(request.headers["Token"])
        return _json({"errorCode": "0", "data": {"device": [], "totalCount": 0, "pageSize": 100}})

    client, http = _client(handler, clock=clock, skew=120)
    try:
        await client.list_devices()
        clock.now += 100
        await client.list_devices()
        assert tokens == ["token-1"]
        assert device_tokens == ["token-1", "token-1"]

        # 300s lifetime with 120s skew: refresh once now >= expire-120.
        clock.now += 90  # 190s elapsed, 110s of life left
        await client.list_devices()
        assert tokens == ["token-1", "token-2"]
        assert device_tokens[-1] == "token-2"
        assert client.base_url == "https://area.example"
        assert client.user_id == "user-1"
        assert client.token_is_cached() is True
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_expire_time_accepts_millis_duration_and_bare_host():
    clock = Clock(1_700_000_000)
    calls = {"token": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            calls["token"] += 1
            if calls["token"] == 1:
                expire = (clock.now + 500) * 1000  # milliseconds
                area = "area.example.test"
            else:
                expire = 400  # seconds from now
                area = ""
            return _json(_token_body(f"t{calls['token']}", expire=expire, area=area))
        return _json({"errorCode": "0", "data": {"device": [], "totalCount": 0}})

    client, http = _client(handler, clock=clock, skew=120)
    try:
        await client.list_devices()
        assert client.base_url == "https://area.example.test"
        clock.now += 100
        await client.list_devices()
        assert calls["token"] == 1

        clock.now += 300  # inside the 120s skew of the 500s token
        await client.list_devices()
        assert calls["token"] == 2
        assert client.base_url == "https://area.example.test"

        # Duration 400s: still fresh 100s later, refreshed once it enters the skew.
        clock.now += 100
        await client.list_devices()
        assert calls["token"] == 2
        clock.now += 200
        await client.list_devices()
        assert calls["token"] == 3
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_token_inside_skew_is_refetched_every_call():
    clock = Clock(1_700_000_000)
    calls = {"token": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            calls["token"] += 1
            return _json(_token_body(expire=30, area=""))
        return _json({"errorCode": "0", "data": {"device": [], "totalCount": 0}})

    client, http = _client(handler, clock=clock, skew=120)
    try:
        await client.list_devices()
        await client.list_devices()
        assert calls["token"] == 2
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_bad_secret_is_an_error_without_the_secret():
    def handler(request: httpx.Request) -> httpx.Response:
        return _json({"errorCode": "OPEN000002", "errorMsg": "Incorrect SK."})

    client, http = _client(handler)
    try:
        with pytest.raises(HikOpenApiError) as caught:
            await client.list_devices()
        assert caught.value.code == "OPEN000002"
        assert SECRET not in str(caught.value)
        assert "secret" in caught.value.message.lower() or "SK" in caught.value.message
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_token_network_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns")

    client, http = _client(handler)
    try:
        with pytest.raises(HikOpenApiError) as caught:
            await client.warmup()
        assert caught.value.code == "NETWORK"
        assert SECRET not in str(caught.value)
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_devices_are_paginated_and_repeat_pages_stop():
    pages = {
        1: [
            {"id": "1", "name": "NVR A", "serialNo": "AAA", "onlineStatus": 1, "type": "DS-1"},
            {"id": "2", "name": "NVR B", "serialNo": "BBB", "onlineStatus": 0, "version": "v1"},
        ],
        2: [
            {"id": "3", "name": "NVR C", "serialNo": "CCC", "onlineStatus": "1"},
        ],
    }
    seen_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        body = _body(request)
        seen_pages.append(body["pageIndex"])
        assert body["pageSize"] == 2
        assert request.headers["Token"] == "token-1"
        page = body["pageIndex"]
        return _json(
            {
                "errorCode": "0",
                "data": {
                    "pageIndex": page,
                    "pageSize": 2,
                    "totalCount": 3,
                    "device": pages.get(page, []),
                },
            }
        )

    client, http = _client(handler, page_size=2)
    try:
        devices = await client.list_devices()
        assert seen_pages == [1, 2]
        assert [(d.serial, d.name, d.online) for d in devices] == [
            ("AAA", "NVR A", True),
            ("BBB", "NVR B", False),
            ("CCC", "NVR C", True),
        ]
        assert devices[0].device_type == "DS-1"
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_repeated_device_page_does_not_loop():
    calls = {"pages": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        calls["pages"] += 1
        return _json(
            {
                "errorCode": "0",
                "data": {
                    "totalCount": 9999,
                    "device": [
                        {"serialNo": "SAME", "name": "NVR", "onlineStatus": 1},
                        {"serialNo": "SAME2", "name": "NVR2", "onlineStatus": 1},
                    ],
                },
            }
        )

    client, http = _client(handler, page_size=2, max_pages=50)
    try:
        devices = await client.list_devices()
        assert [d.serial for d in devices] == ["SAME", "SAME2"]
        assert calls["pages"] == 2
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_cameras_parse_nested_and_flat_pages():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        body = _body(request)
        assert body["filter"] == {"areaID": "-1", "includeSubArea": "1"}
        if body["pageIndex"] == 1:
            return _json(
                {
                    "errorCode": "0",
                    "data": {
                        "totalCount": 3,
                        "pageSize": 2,
                        "camera": [
                            {
                                "id": "cam-nested",
                                "name": "Camera 13",
                                "online": "1",
                                "area": {"name": "Reception"},
                                "device": {
                                    "devInfo": {"serialNo": "J32355571"},
                                    "channelInfo": {"no": "13"},
                                },
                            },
                            {
                                "name": "Door",
                                "deviceSerial": "NVR9",
                                "channelNo": 4,
                                "onlineStatus": 0,
                            },
                        ],
                    },
                }
            )
        return _json(
            {
                "errorCode": "0",
                "data": {
                    "totalCount": 3,
                    "camera": [
                        {
                            "cameraName": "Yard",
                            "serialNo": "NVR9",
                            "channel": "5",
                            "status": "online",
                        },
                        {"name": "skip-me"},
                    ],
                },
            }
        )

    client, http = _client(handler, page_size=2)
    try:
        cameras = await client.list_cameras()
        assert [(c.device_serial, c.channel_no, c.name, c.online) for c in cameras] == [
            ("J32355571", 13, "Camera 13", True),
            ("NVR9", 4, "Door", False),
            ("NVR9", 5, "Yard", True),
        ]
        assert cameras[0].id == "cam-nested"
        assert cameras[0].area_name == "Reception"
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_snapshot_downloads_jpeg_and_ignores_token_on_url():
    downloaded = {"token": None}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        if request.url.path.endswith("/capturePic"):
            sent = _body(request)
            assert sent == {"deviceSerial": "F68147103", "channelNo": 2}
            assert request.headers["Token"] == "token-1"
            return _json(
                {
                    "errorCode": "0",
                    "data": {
                        "captureUrl": "https://cdn.example/snap.jpg?X-Amz-Signature=abc",
                        "isEncrypted": 0,
                    },
                }
            )
        downloaded["token"] = request.headers.get("Token")
        assert request.url.host == "cdn.example"
        return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})

    client, http = _client(handler)
    try:
        body = await client.capture_snapshot("F68147103", 2)
        assert body == JPEG
        assert downloaded["token"] is None
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_snapshot_accepts_inline_base64_and_raw_jpeg():
    mode = {"kind": "b64"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        if mode["kind"] == "b64":
            return _json(
                {
                    "errorCode": "0",
                    "data": {"isEncrypted": "0", "picData": base64.b64encode(JPEG).decode()},
                }
            )
        return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})

    client, http = _client(handler)
    try:
        assert await client.capture_snapshot("SER", 1) == JPEG
        mode["kind"] = "raw"
        assert await client.capture_snapshot("SER", 1) == JPEG
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_encrypted_flag_does_not_download():
    hits = {"cdn": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        if request.url.host == "cdn.example":
            hits["cdn"] += 1
            return httpx.Response(200, content=JPEG)
        return _json(
            {
                "errorCode": "0",
                "data": {"isEncrypted": 1, "captureUrl": "https://cdn.example/encrypted.jpg"},
            }
        )

    client, http = _client(handler)
    try:
        with pytest.raises(HikOpenApiEncryptedError) as caught:
            await client.capture_snapshot("NVR", 1)
        assert caught.value.code == "ENCRYPTED"
        assert "hike" in caught.value.message
        assert "encryption" in caught.value.message.lower()
        assert hits["cdn"] == 0
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_hike_header_on_body_or_download_is_encrypted():
    mode = {"kind": "raw"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        if mode["kind"] == "raw":
            return httpx.Response(
                200,
                content=HIKE,
                headers={"content-type": "application/octet-stream"},
            )
        if request.url.path.endswith("/capturePic"):
            return _json(
                {
                    "errorCode": "0",
                    "data": {"isEncrypted": 0, "captureUrl": "https://cdn.example/hike.bin"},
                }
            )
        return httpx.Response(200, content=HIKE)

    client, http = _client(handler)
    try:
        with pytest.raises(HikOpenApiEncryptedError):
            await client.capture_snapshot("NVR", 1)
        mode["kind"] = "url"
        with pytest.raises(HikOpenApiEncryptedError) as caught:
            await client.capture_snapshot("NVR", 1)
        assert caught.value.message == ENCRYPTED_MESSAGE
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_device_timeout_and_non_jpeg():
    mode = {"kind": "timeout"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        if mode["kind"] == "timeout":
            return _json({"errorCode": "OPEN000555", "errorMsg": "Device response timed out."})
        if request.url.path.endswith("/capturePic"):
            return _json(
                {
                    "errorCode": "0",
                    "data": {"isEncrypted": 0, "captureUrl": "https://cdn.example/not.jpg"},
                }
            )
        return httpx.Response(200, content=b"GIF89a-not-a-jpeg")

    client, http = _client(handler)
    try:
        with pytest.raises(HikOpenApiTimeoutError) as timed:
            await client.capture_snapshot("NVR", 3)
        assert timed.value.code == DEVICE_TIMEOUT_CODE
        assert "OPEN000555" in timed.value.message
        assert "online" in timed.value.message.lower()

        mode["kind"] = "gif"
        with pytest.raises(HikOpenApiError) as bad:
            await client.capture_snapshot("NVR", 3)
        assert bad.value.code == "NOT_JPEG"
        assert "ffd8ff" in bad.value.message
        assert not isinstance(bad.value, HikOpenApiTimeoutError)
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_snapshot_without_picture_and_bad_channel():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        return _json({"errorCode": "0", "data": {"isEncrypted": 0}})

    client, http = _client(handler)
    try:
        with pytest.raises(HikOpenApiError) as empty:
            await client.capture_snapshot("NVR", 1)
        assert empty.value.code == "NO_SNAPSHOT"
        with pytest.raises(HikOpenApiError) as param:
            await client.capture_snapshot("", 1)
        assert param.value.code == "PARAM"
        with pytest.raises(HikOpenApiError):
            await client.capture_snapshot("NVR", 0)
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_expired_token_is_refreshed_once():
    state = {"token": 0, "devices": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            state["token"] += 1
            return _json(_token_body(f"tok-{state['token']}", area=""))
        state["devices"] += 1
        if state["devices"] == 1:
            assert request.headers["Token"] == "tok-1"
            return _json({"errorCode": "OPEN000006", "errorMsg": "Token expired."})
        assert request.headers["Token"] == "tok-2"
        return _json({"errorCode": "0", "data": {"device": [], "totalCount": 0}})

    client, http = _client(handler)
    try:
        assert await client.list_devices() == []
        assert state == {"token": 2, "devices": 2}
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_expired_token_does_not_retry_forever():
    calls = {"token": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            calls["token"] += 1
            return _json(_token_body(area=""))
        return _json({"errorCode": "OPEN000007", "errorMsg": "Token exception."})

    client, http = _client(handler)
    try:
        with pytest.raises(HikOpenApiError) as caught:
            await client.list_devices()
        assert caught.value.code == "OPEN000007"
        assert calls["token"] == 2
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_concurrent_lists_share_one_token_fetch():
    state = {"token": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            state["token"] += 1
            return _json(_token_body(area=""))
        return _json({"errorCode": "0", "data": {"device": [], "totalCount": 0}})

    client, http = _client(handler)
    try:
        await asyncio.gather(client.list_devices(), client.list_cameras())
        assert state["token"] == 1
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_offline_device_error_and_download_failure():
    mode = {"kind": "offline"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            return _json(_token_body(area=""))
        if mode["kind"] == "offline":
            return _json({"errorCode": "OPEN000554"})
        if request.url.path.endswith("/capturePic"):
            return _json(
                {
                    "errorCode": "0",
                    "data": {"captureUrl": "https://cdn.example/missing.jpg", "isEncrypted": 0},
                }
            )
        return httpx.Response(404, content=b"missing")

    client, http = _client(handler)
    try:
        with pytest.raises(HikOpenApiError) as offline:
            await client.capture_snapshot("NVR", 1)
        assert offline.value.code == "OPEN000554"
        assert "offline" in offline.value.message.lower()
        mode["kind"] = "download"
        with pytest.raises(HikOpenApiError) as missing:
            await client.capture_snapshot("NVR", 1)
        assert missing.value.code == "DOWNLOAD"
    finally:
        await http.aclose()


def test_singleton_bind():
    assert get_hik_openapi_client() is None
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: _json({})))
    client = HikOpenApiClient(APP_KEY, SECRET, http=http)
    bind_hik_openapi_client(client)
    assert get_hik_openapi_client() is client
    bind_hik_openapi_client(None)


@pytest.mark.asyncio
async def test_routes_prefer_openapi_and_map_snapshot_errors(monkeypatch: pytest.MonkeyPatch):
    tenant = TenantContext(tenant_id="salon", role="admin")

    class OpenApi:
        async def list_devices(self) -> list[HikOpenDevice]:
            return [HikOpenDevice(serial="AAA", name="NVR", online=True, device_type="DS")]

        async def list_cameras(self) -> list[HikOpenCamera]:
            return [
                HikOpenCamera(
                    id="cam-1",
                    name="Door",
                    device_serial="AAA",
                    channel_no=2,
                    online=False,
                )
            ]

        async def capture_snapshot(self, serial: str, channel_no: int) -> bytes:
            if serial == "AAA":
                assert channel_no == 2
            if serial == "timeout":
                raise HikOpenApiTimeoutError()
            if serial == "enc":
                raise HikOpenApiEncryptedError()
            if serial == "bad":
                raise HikOpenApiError("OPEN000002", "HIK_APP_SECRET was rejected.")
            return JPEG

    monkeypatch.setattr(hik_routes, "get_or_create_hik_openapi_client", lambda: OpenApi())

    devices = await hik_routes.list_hikconnect_devices(tenant)
    assert devices["source"] == "openapi"
    assert devices["devices"][0]["serial"] == "AAA"
    assert devices["devices"][0]["status"] == "online"

    cameras = await hik_routes.list_hikconnect_cameras(tenant)
    assert cameras["source"] == "openapi"
    assert cameras["cameras"][0] == {
        "device_serial": "AAA",
        "camera_id": "cam-1",
        "name": "Door",
        "channel_no": 2,
        "status": "offline",
    }

    shot = await hik_routes.hikconnect_snapshot("AAA", 2, tenant, _Rows([]))
    assert shot.body == JPEG
    assert shot.media_type == "image/jpeg"
    assert shot.headers["cache-control"] == "no-store"

    with pytest.raises(HTTPException) as timed:
        await hik_routes.hikconnect_snapshot("timeout", 1, tenant, _Rows([]))
    assert timed.value.status_code == 504
    assert "OPEN000555" in timed.value.detail

    with pytest.raises(HTTPException) as encrypted:
        await hik_routes.hikconnect_snapshot("enc", 1, tenant, _Rows([]))
    assert encrypted.value.status_code == 422
    assert "hike" in encrypted.value.detail

    with pytest.raises(HTTPException) as rejected:
        await hik_routes.hikconnect_snapshot("bad", 1, tenant, _Rows([]))
    assert rejected.value.status_code == 502

    with pytest.raises(HTTPException) as channel:
        await hik_routes.hikconnect_snapshot("AAA", 0, tenant)
    assert channel.value.status_code == 422


@pytest.mark.asyncio
async def test_routes_fall_back_to_app_client_without_openapi_keys(monkeypatch: pytest.MonkeyPatch):
    tenant = TenantContext(tenant_id="salon", role="admin")
    monkeypatch.setattr(hik_routes, "get_or_create_hik_openapi_client", lambda: None)

    class AppCamera:
        device_serial = "SER"
        camera_id = "app-cam"
        name = "App cam"
        channel_no = 1
        signal_status = 1

    class AppDevice:
        serial = "SER"
        name = "App NVR"
        device_type = "NVR"
        version = "1"
        offline = False

    class AppClient:
        async def list_all_cameras(self):
            return [AppCamera()]

        async def get_devices(self):
            return [AppDevice()]

        async def get_snapshot_jpeg(self, serial: str, channel: int) -> bytes | None:
            assert channel == 1
            if serial == "hike":
                return HIKE
            if serial == "gif":
                return b"GIF89a-not-a-jpeg"
            if serial == "empty":
                return None
            assert serial == "SER"
            return JPEG

    monkeypatch.setattr(hik_routes, "get_hikconnect_client", lambda: AppClient())

    cameras = await hik_routes.list_hikconnect_cameras(tenant)
    assert cameras["source"] == "app"
    assert cameras["cameras"][0]["camera_id"] == "app-cam"

    devices = await hik_routes.list_hikconnect_devices(tenant)
    assert devices["source"] == "app"
    assert devices["devices"][0]["serial"] == "SER"

    shot = await hik_routes.hikconnect_snapshot("SER", 1, tenant, _Rows([]))
    assert shot.body == JPEG

    with pytest.raises(HTTPException) as encrypted:
        await hik_routes.hikconnect_snapshot("hike", 1, tenant, _Rows([]))
    assert encrypted.value.status_code == 422
    assert "hike" in encrypted.value.detail

    with pytest.raises(HTTPException) as not_jpeg:
        await hik_routes.hikconnect_snapshot("gif", 1, tenant, _Rows([]))
    assert not_jpeg.value.status_code == 502

    with pytest.raises(HTTPException) as empty:
        await hik_routes.hikconnect_snapshot("empty", 1, tenant, _Rows([]))
    assert empty.value.status_code == 502

    monkeypatch.setattr(hik_routes, "get_hikconnect_client", lambda: None)
    with pytest.raises(HTTPException) as missing:
        await hik_routes.list_hikconnect_cameras(tenant)
    assert missing.value.status_code == 400
    assert "HIK_APP_KEY" in missing.value.detail


@pytest.mark.asyncio
async def test_snapshot_of_another_salon_is_forbidden(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(hik_routes, "get_or_create_hik_openapi_client", lambda: None)

    class AppClient:
        async def get_snapshot_jpeg(self, serial: str, channel: int) -> bytes:
            assert serial == "SER"
            assert channel == 1
            return JPEG

    monkeypatch.setattr(hik_routes, "get_hikconnect_client", lambda: AppClient())
    owned = _Rows([_Owned("salon-a")])
    owner = TenantContext(tenant_id="salon-a", role="viewer")
    other = TenantContext(tenant_id="salon-b", role="admin")
    superadmin = TenantContext(tenant_id="__all__", role="superadmin")

    shot = await hik_routes.hikconnect_snapshot("SER", 1, owner, owned)
    assert shot.body == JPEG
    shot = await hik_routes.hikconnect_snapshot("SER", 1, superadmin, owned)
    assert shot.body == JPEG
    # Not imported yet: same visibility as the cloud device list.
    shot = await hik_routes.hikconnect_snapshot("SER", 1, other, _Rows([]))
    assert shot.body == JPEG

    with pytest.raises(HTTPException) as denied:
        await hik_routes.hikconnect_snapshot("SER", 1, other, owned)
    assert denied.value.status_code == 403
    # 101/102/103 and any other stream suffix are camera 1.
    for alias in (101, 102, 103, 199):
        with pytest.raises(HTTPException) as aliased:
            await hik_routes.hikconnect_snapshot("SER", alias, other, owned)
        assert aliased.value.status_code == 403
    shot = await hik_routes.hikconnect_snapshot("SER", 103, owner, owned)
    assert shot.body == JPEG
    stored_as_stream = _Rows([_Owned("salon-a", ezviz_channel=101)])
    with pytest.raises(HTTPException) as stored_alias:
        await hik_routes.hikconnect_snapshot("SER", 1, other, stored_as_stream)
    assert stored_alias.value.status_code == 403

    # Padding must not skip the row and still capture the trimmed serial.
    seen: list[str] = []

    class OpenApi:
        async def capture_snapshot(self, serial: str, channel_no: int) -> bytes:
            seen.append(serial)
            assert channel_no == 1
            return JPEG

    monkeypatch.setattr(hik_routes, "get_or_create_hik_openapi_client", lambda: OpenApi())
    with pytest.raises(HTTPException) as padded:
        await hik_routes.hikconnect_snapshot(" SER ", 1, other, owned)
    assert padded.value.status_code == 403
    assert seen == []
    shot = await hik_routes.hikconnect_snapshot(" SER ", 1, owner, owned)
    assert shot.body == JPEG
    assert seen == ["SER"]


@pytest.mark.asyncio
async def test_isapi_snapshot_skips_raw_stream_id_of_another_camera():
    """Channel 103 is camera 1 stream 3. Do not also request that raw id for camera 103."""
    from sentinel.services.hikconnect.client import HikConnectClient

    client = HikConnectClient("user@example.com", "password", "ru")
    seen: list[str] = []

    class _Response:
        headers = {"content-type": "application/json"}
        content = b'{"error":1}'

        def json(self) -> dict[str, int]:
            return {"error": 1}

    async def isapi(
        serial: str,
        api_data: str,
        channel: int = 1,
        api_key: str = "100044",
    ) -> _Response:
        assert serial == "SER"
        assert channel == 103
        seen.append(api_data)
        return _Response()

    client.isapi = isapi  # type: ignore[method-assign]
    assert await client.get_snapshot_jpeg("SER", 103) is None
    assert any(path.endswith("/channels/10301/picture") for path in seen)
    assert not any(path.endswith("/channels/103/picture") for path in seen)
    await client.close()


@pytest.mark.asyncio
async def test_stale_rejection_does_not_drop_a_replacement_token():
    calls = {"token": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token/get"):
            calls["token"] += 1
            return _json(_token_body(f"tok-{calls['token']}", area=""))
        if request.headers["Token"] == "tok-1":
            return _json({"errorCode": "OPEN000006", "errorMsg": "Token expired."})
        return _json({"errorCode": "0", "data": {"device": [], "totalCount": 0}})

    client, http = _client(handler)
    try:
        assert await client.list_devices() == []
        assert calls["token"] == 2
        assert client.access_token == "tok-2"
        await client._drop_rejected_token("tok-1")
        assert client.access_token == "tok-2"
        await client.list_devices()
        assert calls["token"] == 2
    finally:
        await http.aclose()


@pytest.mark.asyncio
async def test_aclose_clears_singleton():
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: _json({})))
    client = HikOpenApiClient(APP_KEY, SECRET, http=http)
    bind_hik_openapi_client(client)
    await aclose_hik_openapi_client()
    assert get_hik_openapi_client() is None
    # Injected client is not closed by the singleton helper.
    await http.aclose()
