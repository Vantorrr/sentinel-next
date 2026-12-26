"""
Hik-Connect cloud integration.

Two clients share these routes:

* Teams OpenAPI (HCCGW) when ``HIK_APP_KEY`` and ``HIK_APP_SECRET`` are set.
  Device lists, camera lists, and live JPEGs use it, with no PC on site.
* The Hik-Connect app login (email + password) remains for HLS import.
"""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.auth import TenantContext, get_current_tenant, require_superadmin
from sentinel.core.config import get_settings
from sentinel.db.base import get_db
from sentinel.db.models.camera import CameraRecord
from sentinel.db.models.tenant import Tenant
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
    DEFAULT_TEAM,
    RequestBudget,
    configured_teams,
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
        "status": "unknown" if camera.online is None else ("online" if camera.online else "offline"),
    }


def _device_row_openapi(device: HikOpenDevice) -> dict:
    return {
        "serial": device.serial,
        "name": device.name,
        "type": device.device_type,
        "version": device.version,
        "status": "online" if device.online else "offline",
    }


class HikConnectLogin(BaseModel):
    email: str
    password: str
    region: str = "ru"


class ImportCameraBody(BaseModel):
    hik_team: str = Field(default=DEFAULT_TEAM, pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    device_serial: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    channel_no: int = Field(default=1, ge=1, le=65535)
    name: str = Field(default="", max_length=255)
    location_id: str = Field(default="default", max_length=128)
    poll_interval_sec: int = Field(default=5, ge=3, le=30)
    tenant_id: str | None = None
    create_only: bool = False  # Bulk imports must not overwrite an existing binding.
    quality: int = 2  # 1=HD 2=SD


def _team_client(team: str):
    client = get_or_create_hik_openapi_client(team)
    if client is None and team != DEFAULT_TEAM:
        raise HTTPException(404, "Подключение не найдено")
    return client


async def _bindings(
    tenant: TenantContext, db: AsyncSession, team: str, *, openapi: bool,
) -> set[tuple[str, int]] | None:
    """A shared cloud credential grants no implicit access to other salons.

    A legacy app binding does not authorize an OpenAPI channel, even if it
    happens to use the same serial and channel number.
    """
    if tenant.role == "superadmin":
        return None
    rows = (await db.execute(
        select(CameraRecord).where(
            CameraRecord.tenant_id == tenant.tenant_id,
            CameraRecord.hik_team == team,
            CameraRecord.enabled.is_(True),
        )
    )).scalars()
    if openapi:
        return {
            (row.hik_serial, row.hik_channel) for row in rows
            if row.hik_serial and row.hik_channel and row.source_type == "hikconnect_openapi"
        }
    return {
        (row.ezviz_serial, row.ezviz_channel or 1) for row in rows
        if row.ezviz_serial and row.source_type == "stream"
    }


@router.get("/teams")
async def teams(
    _: TenantContext = Depends(require_superadmin),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Account-wide capacity is visible only to the platform operator."""
    rows = (await db.execute(
        select(CameraRecord).where(
            CameraRecord.source_type == "hikconnect_openapi", CameraRecord.enabled.is_(True)
        )
    )).scalars().all()
    result = []
    for team in configured_teams():
        cameras = [cam for cam in rows if cam.hik_team == team]
        result.append({
            "id": team,
            "cameras": len(cameras),
            "requests_per_sec": round(sum(1 / max(3, cam.poll_interval_sec) for cam in cameras), 3),
            "budget": round(1000 / RequestBudget.spacing_ms, 2),
        })
    return {"teams": result}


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
    tenant: TenantContext = Depends(get_current_tenant),
    team: str = DEFAULT_TEAM,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """List NVRs. OpenAPI is used when an app key and secret are configured."""
    openapi = _team_client(team)
    bindings = await _bindings(tenant, db, team, openapi=openapi is not None)
    if bindings == set():
        return {"source": "openapi" if openapi else "app", "devices": []}
    allowed = None if bindings is None else {serial for serial, _ in bindings}
    if openapi is not None:
        try:
            devices = await openapi.list_devices()
        except HikOpenApiError as exc:
            raise _openapi_http(exc) from exc
        return {
            "source": "openapi",
            "devices": [_device_row_openapi(device) for device in devices
                        if allowed is None or device.serial in allowed],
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
            for device in devices if allowed is None or device.serial in allowed
        ],
    }


async def _attach_bindings(
    cameras: list[dict], db: AsyncSession, team: str, *, openapi: bool,
) -> None:
    """Only for network operators. Disabled assignments also reserve a channel."""
    serial = CameraRecord.hik_serial if openapi else CameraRecord.ezviz_serial
    channel = CameraRecord.hik_channel if openapi else CameraRecord.ezviz_channel
    rows = await db.execute(
        select(serial, channel, CameraRecord.tenant_id, CameraRecord.name, CameraRecord.enabled)
        .where(
            CameraRecord.hik_team == team,
            CameraRecord.source_type == ("hikconnect_openapi" if openapi else "stream"),
            serial.is_not(None),
        )
    )
    bindings = {
        (sn, ch or 1): {"tenant_id": owner, "name": name, "enabled": enabled}
        for sn, ch, owner, name, enabled in rows
    }
    for camera in cameras:
        camera["binding"] = bindings.get((camera["device_serial"], camera["channel_no"]))


@router.get("/cameras")
async def list_hikconnect_cameras(
    tenant: TenantContext = Depends(get_current_tenant),
    team: str = DEFAULT_TEAM,
    db: AsyncSession = Depends(get_db),
    include_bindings: bool = False,
) -> dict:
    """List cameras. OpenAPI is preferred when an app key and secret are configured."""
    if include_bindings and tenant.role != "superadmin":
        raise HTTPException(403, "Реестр подключений доступен только администратору сети")
    openapi = _team_client(team)
    allowed = await _bindings(tenant, db, team, openapi=openapi is not None)
    if allowed == set():
        return {"source": "openapi" if openapi else "app", "cameras": []}
    if openapi is not None:
        try:
            cameras = await openapi.list_cameras()
        except HikOpenApiError as exc:
            raise _openapi_http(exc) from exc
        rows = [_camera_row_openapi(camera) for camera in cameras
                if allowed is None or (camera.device_serial, camera.channel_no) in allowed]
        if include_bindings:
            await _attach_bindings(rows, db, team, openapi=True)
        return {"source": "openapi", "cameras": rows}

    client = get_hikconnect_client()
    if not client:
        raise HTTPException(
            400,
            "Hik-Connect не подключён. Задайте HIK_APP_KEY и HIK_APP_SECRET "
            "или войдите через админ-панель (email + пароль от приложения).",
        )
    try:
        cameras = await client.list_all_cameras()
        rows = [
            {
                "device_serial": c.device_serial,
                "camera_id": c.camera_id,
                "name": c.name,
                "channel_no": c.channel_no,
                "status": "online" if c.signal_status == 1 else "offline",
            }
            for c in cameras if allowed is None or (c.device_serial, c.channel_no) in allowed
        ]
        if include_bindings:
            await _attach_bindings(rows, db, team, openapi=False)
        return {"source": "app", "cameras": rows}
    except HikConnectError as exc:
        raise HTTPException(400, f"Hik-Connect: {exc.message}") from exc


@router.get("/snapshot/{serial}")
async def hikconnect_snapshot(
    serial: str,
    channel: int = 1,
    tenant: TenantContext = Depends(get_current_tenant),
    team: str = DEFAULT_TEAM,
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Live JPEG from an NVR channel. OpenAPI when configured, else the app ISAPI proxy."""
    if channel < 1:
        raise HTTPException(422, "Номер канала должен быть 1 или больше.")

    openapi = _team_client(team)
    allowed = await _bindings(tenant, db, team, openapi=openapi is not None)
    if allowed is not None and (serial, channel) not in allowed:
        raise HTTPException(404, "Камера не найдена")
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
        jpeg = await client.get_snapshot_jpeg(serial, channel)
    except HikConnectError as exc:
        raise HTTPException(400, f"Hik-Connect: {exc.message}") from exc
    if not jpeg:
        raise HTTPException(
            502,
            "Снимок не получен. Облако не вернуло JPEG для этого канала.",
        )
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
    if tenant.role not in {"admin", "superadmin"}:
        raise HTTPException(403, "Требуются права администратора")
    owner = body.tenant_id or tenant.tenant_id
    if owner == "__all__":
        raise HTTPException(422, "Выберите салон")
    if tenant.role != "superadmin" and owner != tenant.tenant_id:
        raise HTTPException(403, "Нет доступа к салону")
    team = body.hik_team
    openapi = _team_client(team)
    allowed = await _bindings(tenant, db, team, openapi=openapi is not None)
    key = (body.device_serial, body.channel_no)
    if allowed is not None and key not in allowed:
        raise HTTPException(403, "Новый канал к салону привязывает администратор сети")

    salon = await db.get(Tenant, owner)
    if not salon or not salon.is_active:
        raise HTTPException(404, "Активный салон не найден")
    if openapi is not None:
        channel_key = f"sentinel-hik/{team}/{body.device_serial}/{body.channel_no}"
        cam_id = f"hc-{uuid5(NAMESPACE_URL, channel_key).hex}"
    else:
        cam_id = f"hik-{body.device_serial}-ch{body.channel_no}"
    existing = await db.get(CameraRecord, cam_id)
    if hik_upsert_action(existing.tenant_id if existing else None, owner) == "forbidden":
        raise HTTPException(409, "Канал уже закреплён за другим салоном")
    if existing is not None and body.create_only:
        raise HTTPException(409, "Канал уже подключён к этому салону")
    if not existing:
        cameras = (await db.execute(
            select(CameraRecord.id).where(CameraRecord.tenant_id == owner)
        )).scalars().all()
        if len(cameras) >= salon.max_cameras:
            raise HTTPException(409, "Достигнут лимит камер салона")
    manager = get_manager()
    if not manager.diagnostics(cam_id) and len(manager.list_cameras()) >= get_settings().MAX_CAMERAS:
        raise HTTPException(409, "Достигнут лимит камер сервера")

    name = body.name.strip() or f"Hik {body.device_serial} CH{body.channel_no}"
    record = existing or CameraRecord(id=cam_id, tenant_id=owner)
    if openapi is not None:
        try:
            channels = await openapi.list_cameras()
        except HikOpenApiError as exc:
            raise _openapi_http(exc) from exc
        channel = next(
            (c for c in channels if (c.device_serial, c.channel_no) == key), None
        )
        if not channel:
            raise HTTPException(404, "Канал отсутствует в Hik-Connect")
        name = body.name.strip() or channel.name or name
        record.source_type = "hikconnect_openapi"
        record.hik_team = team
        record.hik_serial, record.hik_channel = key
        record.poll_interval_sec = body.poll_interval_sec
        record.ezviz_serial = record.ezviz_channel = None
        record.url = ""
        record.fps_inference = 1
    else:
        if existing and existing.source_type == "hikconnect_openapi":
            raise HTTPException(503, "Для этой камеры требуются ключи Hik-Connect OpenAPI")
        client = get_hikconnect_client()
        if not client:
            raise HTTPException(400, "Hik-Connect не подключён")
        try:
            stream = await client.get_live_stream_url(
                serial=body.device_serial, channel=body.channel_no, quality=body.quality,
            )
        except HikConnectError as exc:
            raise HTTPException(422, detail={
                "code": "cloud_stream_unavailable",
                "message": f"Облако не отдало поток: {exc.message}",
                "host_class": "",
                "requirement": "edge_same_lan",
            }) from exc
        verdict = assess_hik_stream(stream.url, stream.protocol)
        if not verdict.ok:
            raise HTTPException(422, detail=verdict.as_detail())
        record.source_type = "stream"
        record.url = stream.url
        record.ezviz_serial, record.ezviz_channel = key
        record.fps_inference = 10 if body.quality == 2 else 5
    record.enabled = True
    record.name = name[:255]
    # The camera API returns the runtime ID with the tenant prefix already attached.
    record.location_id = body.location_id.removeprefix(owner + "/") or "default"
    if existing is None:
        db.add(record)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Канал уже зарегистрирован") from exc

    from sentinel.api.routes.cameras import camera_config

    config = camera_config(record)
    if existing:
        manager.remove_camera(cam_id)
    manager.add_camera(config)
    return next(row for row in manager.list_cameras() if row["id"] == cam_id)


@router.post("/refresh/{camera_id}")
async def refresh_hikconnect_stream(
    camera_id: str,
    tenant: TenantContext = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Refresh HLS stream URL for a Hik-Connect camera (tokens expire ~24h)."""
    if tenant.role not in {"admin", "superadmin"}:
        raise HTTPException(403, "Требуются права администратора")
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
