"""
WebSocket event gateway — tenant-isolated.

Clients connect to /ws/events?token=<JWT|API_KEY> and receive
only events belonging to their tenant. Superadmin sees all.
"""

from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from loguru import logger
from pydantic import BaseModel

from sentinel.core.auth import TenantContext, _active_context, require_ws_auth
from sentinel.core.events import EventBus, SentinelEvent

router = APIRouter(tags=["websocket"])

SUPERADMIN_TENANT = "__all__"


class ConnectionFilter(BaseModel):
    location_ids: list[str] = []
    event_types: list[str] = []


def visible_event(tenant: TenantContext, event: SentinelEvent) -> bool:
    if tenant.role == "superadmin" and tenant.tenant_id == SUPERADMIN_TENANT:
        return True
    if not tenant.tenant_id or tenant.tenant_id == SUPERADMIN_TENANT:
        return False
    if tenant.user_id == "demo" and event.camera_id != "demo-cam-1":
        return False
    return event.tenant_id == tenant.tenant_id


@router.websocket("/ws/events")
async def events_gateway(
    websocket: WebSocket,
    tenant: TenantContext = Depends(require_ws_auth),
) -> None:
    await websocket.accept()

    bus = EventBus.get()
    q = bus.subscribe()
    filter_cfg = ConnectionFilter()

    client = f"{websocket.client.host}:{websocket.client.port}" if websocket.client else "unknown"
    logger.info("🔌 WS connected: {} (tenant={})", client, tenant.tenant_id)

    async def recv_filter() -> None:
        nonlocal filter_cfg
        while True:
            try:
                raw = await websocket.receive_text()
                data = json.loads(raw)
                filter_cfg = ConnectionFilter(**data)
            except Exception:
                break

    recv_task = asyncio.create_task(recv_filter())
    next_check = time.monotonic() + 10
    recheck = bool(tenant.telegram_role) or (
        tenant.role == "superadmin" and tenant.user_id != "superadmin"
    )

    try:
        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=30.0)
            except TimeoutError:
                try:
                    await websocket.send_json({"type": "ping"})
                except Exception:
                    break
                continue

            # A revoked personal key may still have an open browser tab.
            if recheck and time.monotonic() >= next_check:
                try:
                    await _active_context(websocket.query_params.get("token", ""))
                except HTTPException:
                    await websocket.close(code=4001, reason="Access revoked")
                    break
                next_check = time.monotonic() + 10

            # Tenant isolation: only send events belonging to this tenant
            if not visible_event(tenant, event):
                continue

            if filter_cfg.location_ids and event.location_id not in filter_cfg.location_ids:
                continue
            if filter_cfg.event_types and event.type not in filter_cfg.event_types:
                continue

            try:
                await websocket.send_text(event.to_json())
            except Exception:
                break

    except WebSocketDisconnect:
        logger.info("🔌 WS disconnected: {}", client)
    except Exception as exc:
        logger.error("WS error: {}", exc)
    finally:
        recv_task.cancel()
        bus.unsubscribe(q)
