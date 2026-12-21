"""
Hik-Connect cloud integration.

Two clients share these routes:

* Teams OpenAPI (HCCGW) when ``HIK_APP_KEY`` and ``HIK_APP_SECRET`` are set.
  Device lists, camera lists, and live JPEGs use it, with no PC on site.
* The Hik-Connect app login (email + password) remains for HLS import.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.auth import TenantContext, get_current_tenant, require_superadmin
from sentinel.db.base import get_db
from sentinel.db.models.camera import CameraRecord
from sentinel.pipeline.camera import CameraConfig
from sentinel.pipeline.manager import get_manager
from sentinel.pipeline.stream_target import (
    assess_hik_stream,
    hik_upsert_action,
    redact_stream_url,
)
from sentinel.services.hikconnect.client import (
    HikConnectError,
    get_hikconnect_client,
    init_hikconnect,
)
from sentinel.services.hikconnect.openapi import (
    ENCRYPTED_MESSAGE,
    HIKE_MAGIC,
    JPEG_MAGIC,
    HikOpenApiEncryptedError,
    HikOpenApiError,
    HikOpenApiTimeoutError,
    HikOpenCamera,
    HikOpenDevice,
    get_or_create_hik_openapi_client,
)

router = APIRouter(prefix="/hikconnect", tags=["hikconnect"])


def _openapi_http(exc: HikOpenApiError) -> HTTPException:
    if isinstance(exc, HikOpenApiTimeoutError):
        return HTTPException(504, exc.message)
    if isinstance(exc, HikOpenApiEncryptedError) or exc.code == "PARAM":
        return HTTPException(422, exc.message)
    return HTTPException(502, exc.message)


def _camera_row_openapi(camera: HikOpenCamera) -> dict:
    return {
        "device_serial": camera.device_serial,
        "camera_id": camera.id,
        "name": camera.name,
        "channel_no": camera.channel_no,
        "status": "online" if camera.online else "offline",
    }


def _device_row_openapi(device: HikOpenDevice) -> dict:
    return {
        "serial": device.serial,
        "name": device.name,
        "type": device.device_type,
        "version": device.version,
        "status": "online" if device.online else "offline",
    }


def _logical_hik_channel(channel: int) -> int:
    """Map a Hikvision ISAPI stream id to the camera number.

    The id is ``camera * 100 + stream``. Camera 1 is 101 (main), 102 (sub),
    and 103 (third). Any other stream suffix is the same camera. The app-client
    snapshot path requests ``/ISAPI/Streaming/channels/{channel}/picture``, so
    103 is the same picture as imported channel 1.
    """
    if channel >= 101 and channel % 100 != 0:
        return channel // 100
    return channel


async def _require_snapshot_owner(
    serial: str,
    channel: int,
    tenant: TenantContext,
    db: AsyncSession,
) -> None:
    """Block a live frame of a channel another salon already imported.

    A channel with no camera row is not assigned yet. Listing that cloud
    account is already available to any signed-in tenant, so the preview is too.
    """
    if tenant.tenant_id == "__all__" or tenant.role == "superadmin":
        return
    logical = _logical_hik_channel(channel)
    result = await db.execute(
        select(CameraRecord).where(CameraRecord.ezviz_serial == serial)
    )
    rows = [
        row
        for row in result.scalars().all()
        if _logical_hik_channel(int(row.ezviz_channel or 0)) == logical
    ]
    if not rows:
        return
    if any(row.tenant_id == tenant.tenant_id for row in rows):
        return
    raise HTTPException(403, "Нет доступа")


def _jpeg_or_http(body: bytes | None) -> bytes:
    """Accept only a real JPEG. ``hike`` means the NVR encrypted the stream."""
    if body and body.startswith(HIKE_MAGIC):
        raise HTTPException(422, ENCRYPTED_MESSAGE)
    if not body or not body.startswith(JPEG_MAGIC):
        raise HTTPException(
            502,
            "Снимок не получен. Облако вернуло не JPEG. "
            "Если на регистраторе включено шифрование потока, отключите его и повторите.",
        )
    return body


class HikConnectLogin(BaseModel):
    email: str
    password: str
    region: str = "ru"


class ImportCameraBody(BaseModel):
    device_serial: str
    channel_no: int = 1
    name: str = ""
    location_id: str = "default"
    quality: int = 2  # 1=HD 2=SD


@router.post("/connect")
async def connect_hikconnect(
    body: HikConnectLogin,
    _: TenantContext = Depends(require_superadmin),
) -> dict:
    """Login to Hik-Connect and list all cameras across all devices."""
    try:
        client = await init_hikconnect(body.email, body.password, body.region)
        devices = await client.get_devices()
        all_cameras = await client.list_all_cameras()
        logger.info(
            "Hik-Connect: logged in, {} devices, {} cameras",
            len(devices), len(all_cameras),
        )
        return {
            "connected": True,
            "devices_found": len(devices),
            "cameras_found": len(all_cameras),
            "devices": [
                {
                    "serial": d.serial,
                    "name": d.name,
                    "type": d.device_type,
                    "version": d.version,
                }
                for d in devices
            ],
            "cameras": [
                {
                    "device_serial": c.device_serial,
                    "camera_id": c.camera_id,
                    "name": c.name,
                    "channel_no": c.channel_no,
                    "status": "online" if c.signal_status == 1 else "offline",
                }
                for c in all_cameras
            ],
        }
    except HikConnectError as exc:
        raise HTTPException(400, f"Hik-Connect: {exc.message}")
    except Exception as exc:
        logger.error("Hik-Connect login error: {}", exc)
        raise HTTPException(500, "Ошибка подключения к Hik-Connect")


@router.get("/devices")
async def list_hikconnect_devices(
    _: TenantContext = Depends(get_current_tenant),
) -> dict:
    """List NVRs. OpenAPI is used when an app key and secret are configured."""
    openapi = get_or_create_hik_openapi_client()
    if openapi is not None:
        try:
            devices = await openapi.list_devices()
        except HikOpenApiError as exc:
            raise _openapi_http(exc) from exc
        return {
            "source": "openapi",
            "devices": [_device_row_openapi(device) for device in devices],
        }

    client = get_hikconnect_client()
    if not client:
        raise HTTPException(
            400,
            "Hik-Connect не подключён. Задайте HIK_APP_KEY и HIK_APP_SECRET "
            "или войдите через админ-панель (email + пароль от приложения).",
        )
    try:
        devices = await client.get_devices()
    except HikConnectError as exc:
        raise HTTPException(400, f"Hik-Connect: {exc.message}") from exc
    return {
        "source": "app",
        "devices": [
            {
                "serial": device.serial,
                "name": device.name,
                "type": device.device_type,
                "version": device.version,
                "status": "offline" if device.offline else "online",
            }
            for device in devices
        ],
    }


@router.get("/cameras")
async def list_hikconnect_cameras(
    _: TenantContext = Depends(get_current_tenant),
) -> dict:
    """List cameras. OpenAPI is preferred when an app key and secret are configured."""
    openapi = get_or_create_hik_openapi_client()
    if openapi is not None:
        try:
            cameras = await openapi.list_cameras()
        except HikOpenApiError as exc:
            raise _openapi_http(exc) from exc
        return {
            "source": "openapi",
            "cameras": [_camera_row_openapi(camera) for camera in cameras],
        }

    client = get_hikconnect_client()
    if not client:
        raise HTTPException(
            400,
            "Hik-Connect не подключён. Задайте HIK_APP_KEY и HIK_APP_SECRET "
            "или войдите через админ-панель (email + пароль от приложения).",
        )
    try:
        cameras = await client.list_all_cameras()
        return {
            "source": "app",
            "cameras": [
                {
                    "device_serial": c.device_serial,
                    "camera_id": c.camera_id,
                    "name": c.name,
                    "channel_no": c.channel_no,
                    "status": "online" if c.signal_status == 1 else "offline",
                }
                for c in cameras
            ],
        }
    except HikConnectError as exc:
        raise HTTPException(400, f"Hik-Connect: {exc.message}") from exc


@router.get("/snapshot/{serial}")
async def hikconnect_snapshot(
    serial: str,
    channel: int = 1,
    tenant: TenantContext = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Live JPEG from an NVR channel. OpenAPI when configured, else the app ISAPI proxy."""
    # Capture strips the serial. The ownership lookup must use that same value,
    # or " SER " misses the camera row and still returns the other salon's frame.
    serial = (serial or "").strip()
    if not serial:
        raise HTTPException(422, "Нужен серийный номер регистратора.")
    if channel < 1:
        raise HTTPException(422, "Номер канала должен быть 1 или больше.")
    channel = _logical_hik_channel(channel)
    await _require_snapshot_owner(serial, channel, tenant, db)

    openapi = get_or_create_hik_openapi_client()
    if openapi is not None:
        try:
            jpeg = await openapi.capture_snapshot(serial, channel)
        except HikOpenApiError as exc:
            raise _openapi_http(exc) from exc
        return Response(
            content=jpeg,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    client = get_hikconnect_client()
    if not client:
        raise HTTPException(
            400,
            "Hik-Connect не подключён. Задайте HIK_APP_KEY и HIK_APP_SECRET "
            "или войдите через админ-панель (email + пароль от приложения).",
        )
    try:
        jpeg = _jpeg_or_http(await client.get_snapshot_jpeg(serial, channel))
    except HikConnectError as exc:
        raise HTTPException(400, f"Hik-Connect: {exc.message}") from exc
    return Response(
        content=jpeg,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/import")
async def import_hikconnect_camera(
    body: ImportCameraBody,
    tenant: TenantContext = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Import a camera from Hik-Connect cloud into Sentinel."""
    if tenant.tenant_id == "__all__":
        raise HTTPException(
            400,
            "Superadmin cannot import cameras. "
            "Войдите пользователем салона: переключения салона нет.",
        )

    client = get_hikconnect_client()
    if not client:
        raise HTTPException(400, "Hik-Connect не подключён")

    try:
        stream = await client.get_live_stream_url(
            serial=body.device_serial,
            channel=body.channel_no,
            quality=body.quality,
        )
    except HikConnectError as exc:
        raise HTTPException(422, detail={
            "code": "cloud_stream_unavailable",
            "message": f"Облако не отдало поток: {exc.message}",
            "host_class": "",
            "requirement": "edge_same_lan",
        })

    verdict = assess_hik_stream(stream.url, stream.protocol)
    if not verdict.ok:
        logger.info("Hik import rejected: {} {}", body.device_serial, verdict.code)
        raise HTTPException(422, detail=verdict.as_detail())

    stream_url = stream.url
    cam_id = f"hik-{body.device_serial}-ch{body.channel_no}"
    cam_name = body.name or f"Hik {body.device_serial} CH{body.channel_no}"
    fps = 10 if body.quality == 2 else 5

    existing = await db.get(CameraRecord, cam_id)
    action = hik_upsert_action(
        existing.tenant_id if existing else None,
        tenant.tenant_id,
    )
    if action == "forbidden":
        raise HTTPException(403, "Access denied")

    if existing is None:
        existing = CameraRecord(
            id=cam_id,
            tenant_id=tenant.tenant_id,
            url=stream_url,
            name=cam_name,
            location_id=body.location_id,
            fps_inference=fps,
            enabled=True,
            ezviz_serial=body.device_serial,
            ezviz_channel=body.channel_no,
        )
        db.add(existing)
    else:
        existing.url = stream_url
        existing.name = cam_name
        existing.location_id = body.location_id
        existing.fps_inference = fps
        existing.enabled = True
        existing.ezviz_serial = body.device_serial
        existing.ezviz_channel = body.channel_no

    await db.commit()

    config = CameraConfig(
        id=cam_id,
        url=stream_url,
        location_id=body.location_id,
        name=cam_name,
        tenant_id=tenant.tenant_id,
        fps_inference=fps,
    )
    manager = get_manager()
    # Replace runtime only after the row is committed. A failed insert must
    # leave a legacy placeholder exactly as it was.
    manager.remove_camera(cam_id)
    manager.add_camera(config)

    row = next((c for c in manager.list_cameras() if c["id"] == cam_id), None)
    logger.info(
        "Imported Hik-Connect camera: {} status={}",
        cam_id,
        (row or {}).get("stream_status"),
    )
    return {
        "id": cam_id,
        "name": cam_name,
        "url": redact_stream_url(stream_url),
        "location_id": body.location_id,
        "running": bool(row and row.get("running")),
        "enabled": True,
        "stream_status": (row or {}).get("stream_status", "connecting"),
        "frames_received": (row or {}).get("frames_received", 0),
        "host_class": (row or {}).get("host_class", ""),
        "requirement": (row or {}).get("requirement", ""),
        "last_error": (row or {}).get("last_error", ""),
        "message": "Кадр ещё не получен. Онлайн появится только после первого кадра.",
    }


@router.post("/refresh/{camera_id}")
async def refresh_hikconnect_stream(
    camera_id: str,
    tenant: TenantContext = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Refresh HLS stream URL for a Hik-Connect camera (tokens expire ~24h)."""
    record = await db.get(CameraRecord, camera_id)
    if not record or not record.ezviz_serial:
        raise HTTPException(404, "Это не Hik-Connect камера")
    if tenant.tenant_id != "__all__" and record.tenant_id != tenant.tenant_id:
        raise HTTPException(403, "Нет доступа")

    client = get_hikconnect_client()
    if not client:
        raise HTTPException(400, "Hik-Connect не подключён")

    try:
        stream = await client.get_live_stream_url(
            serial=record.ezviz_serial,
            channel=record.ezviz_channel or 1,
        )
    except HikConnectError as exc:
        raise HTTPException(400, f"Ошибка обновления: {exc.message}")

    verdict = assess_hik_stream(stream.url, stream.protocol)
    if not verdict.ok:
        return {
            "refreshed": False,
            "camera_id": camera_id,
            "code": verdict.code,
            "message": verdict.message,
            "protocol": stream.protocol,
            "url": redact_stream_url(record.url),
            "lan_substituted": False,
        }

    if stream.url != record.url:
        record.url = stream.url
        await db.commit()

        manager = get_manager()
        manager.remove_camera(camera_id)
        manager.add_camera(CameraConfig(
            id=camera_id,
            url=stream.url,
            location_id=record.location_id or "default",
            name=record.name or camera_id,
            tenant_id=record.tenant_id,
            fps_inference=record.fps_inference or 10,
        ))

    return {
        "refreshed": True,
        "camera_id": camera_id,
        "url": redact_stream_url(stream.url),
        "protocol": stream.protocol,
        "message": "Адрес потока обновлён. Онлайн только после кадра.",
        "lan_substituted": False,
    }


@router.get("/debug-stream/{serial}")
async def debug_hikconnect_stream(
    serial: str,
    channel: int = 1,
    _: TenantContext = Depends(require_superadmin),
) -> dict:
    """Raw Hik stream probe (superadmin) — diagnose empty cloud URLs."""
    client = get_hikconnect_client()
    if not client:
        raise HTTPException(400, "Hik-Connect не подключён")
    try:
        return await client.debug_stream(serial, channel)
    except HikConnectError as exc:
        raise HTTPException(400, f"Hik-Connect: {exc.message}")
    except Exception as exc:
        logger.error("Hik debug-stream error: {}", exc)
        raise HTTPException(500, "Ошибка диагностики потока")


@router.get("/dump-status/{serial}")
async def dump_device_status(
    serial: str,
    _: TenantContext = Depends(require_superadmin),
) -> dict:
    """Raw device statusInfos + ISAPI probe (superadmin)."""
    client = get_hikconnect_client()
    if not client:
        raise HTTPException(400, "Hik-Connect не подключён")
    devices = await client.get_devices()
    # re-fetch raw pagelist page containing serial
    data = await client._api_get(
        "/v3/userdevices/v1/devices/pagelist?groupId=-1&limit=50&offset=0"
        "&filter=TIME_PLAN,CONNECTION,SWITCH,STATUS,STATUS_EXT,WIFI,NODISTURB,P2P,KMS,HIDDNS"
    )
    status = (data.get("statusInfos") or {}).get(serial)
    info = next((d for d in (data.get("deviceInfos") or []) if d.get("deviceSerial") == serial), None)
    isapi_tries = {}
    for path in [
        "GET /ISAPI/System/deviceInfo",
        "GET /ISAPI/System/Network/interfaces",
        "GET /ISAPI/Streaming/channels/102/picture",
        "GET /ISAPI/ContentMgmt/StreamingProxy/channels/101/picture",
    ]:
        try:
            resp = await client.isapi(serial, path, channel=1)
            ctype = resp.headers.get("content-type", "")
            body = resp.content
            preview = body[:200]
            try:
                preview_s = body.decode("utf-8", errors="replace")[:500]
            except Exception:
                preview_s = str(preview)
            isapi_tries[path] = {
                "status_code": resp.status_code,
                "content_type": ctype,
                "bytes": len(body),
                "preview": preview_s,
                "jpeg": body[:3] == b"\xff\xd8\xff",
            }
        except Exception as exc:
            isapi_tries[path] = {"error": str(exc)}
    return {
        "deviceInfo": info,
        "statusInfo": status,
        "parsed": next(({"name": d.name, "local_ip": d.local_ip, "wan_ip": d.wan_ip} for d in devices if d.serial == serial), None),
        "isapi": isapi_tries,
    }



@router.get("/probe-capture/{serial}")
async def probe_capture(
    serial: str,
    channel: int = 1,
    _: TenantContext = Depends(require_superadmin),
) -> dict:
    """Try alternate cloud capture/stream endpoints (superadmin)."""
    client = get_hikconnect_client()
    if not client:
        raise HTTPException(400, "Hik-Connect не подключён")
    await client._ensure_session()
    results = []
    paths = [
        ("GET", f"/v3/devices/{serial}/{channel}/capture?channelNo={channel}"),
        ("GET", f"/v3/userdevices/v1/cameras/capture?deviceSerial={serial}&channelNo={channel}"),
        ("POST", "/v3/devices/capture/image", {"deviceSerial": serial, "channelNo": channel}),
        ("GET", f"/v3/alarms/image?deviceSerial={serial}&channelNo={channel}"),
        ("POST", "/v3/streaming/device/token", {"deviceSerial": serial, "channelNo": channel}),
        ("POST", "/v3/vtm/token", {"deviceSerial": serial, "channelNo": channel}),
        ("GET", f"/v3/devices/{serial}/status"),
        ("POST", "/v3/open/live/address/get", {"deviceSerial": serial, "channelNo": channel, "protocol": 2, "quality": 2}),
        ("POST", "/api/lapp/v2/live/address/get", {"deviceSerial": serial, "channelNo": channel, "protocol": 2}),
    ]
    for method, path, *rest in [(p[0], p[1], p[2] if len(p)>2 else None) for p in [
        ("GET", f"/v3/devices/{serial}/{channel}/capture?channelNo={channel}"),
        ("GET", f"/v3/userdevices/v1/cameras/capture?deviceSerial={serial}&channelNo={channel}"),
        ("POST", "/v3/devices/capture/image"),
        ("POST", "/v3/streaming/device/token"),
        ("POST", "/v3/vtm/token"),
        ("POST", "/v3/open/live/address/get"),
    ]]:
        form = None
        if method == "POST":
            if "capture/image" in path:
                form = {"deviceSerial": serial, "channelNo": channel}
            elif "token" in path:
                form = {"deviceSerial": serial, "channelNo": channel}
            elif "live/address" in path:
                form = {"deviceSerial": serial, "channelNo": channel, "protocol": 2, "quality": 2, "type": 1}
        try:
            if method == "GET":
                data = await client._api_get(path)
            else:
                data = await client._api_post_form(path, form or {})
            results.append({"method": method, "path": path, "data": data})
        except Exception as exc:
            results.append({"method": method, "path": path, "error": str(exc)})
    # Also try EZVIZ RU hosts with same sessionId
    ez_hosts = [
        "https://apiirus.ezvizru.com",
        "https://api.ezvizru.com",
        "https://open.ezvizru.com",
    ]
    for host in ez_hosts:
        for path in [
            f"/v3/userdevices/v1/cameras/capture?deviceSerial={serial}&channelNo={channel}",
            "/v3/streaming/previewParam",
        ]:
            try:
                if path.endswith("previewParam"):
                    resp = await client._http.post(
                        f"{host}{path}",
                        data={
                            "deviceSerial": serial,
                            "channelNo": channel,
                            "streamType": 2,
                            "protocol": 2,
                            "quality": 2,
                        },
                    )
                else:
                    resp = await client._http.get(f"{host}{path}")
                try:
                    payload = resp.json()
                except Exception:
                    payload = {"text": resp.text[:300]}
                results.append({"host": host, "path": path, "status": resp.status_code, "data": payload})
            except Exception as exc:
                results.append({"host": host, "path": path, "error": str(exc)})
    return {"serial": serial, "channel": channel, "results": results}
