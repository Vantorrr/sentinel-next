"""Persist one episode per salon/camera/zone/rule, including fresh observations.

SQL is authoritative for reviews and recovery after a Redis restart. Redis stores
shared debounce keys, the active episode id, and per-zone visual trigger cooldowns.
The delivery outbox joins the same transaction as the incident.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.config import get_settings
from sentinel.core.events import EventBus, EventType, SentinelEvent
from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.person import Alert, AlertReview, Person
from sentinel.db.models.tenant import Tenant
from sentinel.services.ai.zone_tracker import EMPTY_CODE, DeskTiming
from sentinel.services.analytics.evidence import (
    attach_photo,
    evidence_cutoff,
    purge_expired_files,
    read_photo as read_photo,
)
from sentinel.services.analytics.rules import effective_rules, is_open, load_policy

cfg = get_settings()
STALE = timedelta(seconds=60)
TIMERS = {
    EventType.CLIENT_UNATTENDED: "RB-CH3-UNATTENDED",
    EventType.STAFF_ABSENT: EMPTY_CODE,
}
ALERT_EVENTS = {*TIMERS, EventType.FRAUD_ALERT, EventType.ZONE_VIOLATION}
TRANSITIONS = {
    "new": {"acknowledged", "resolved", "false_positive", "disputed"},
    "acknowledged": {"resolved", "false_positive", "disputed"},
    "disputed": {"acknowledged", "resolved", "false_positive"},
}


def _key(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


async def _claim(key: str, seconds: int) -> bool:
    redis = EventBus.get()._pub
    if redis is None:
        return True
    try:
        return bool(await redis.set(f"sentinel:cooldown:{key}", "1", nx=True, ex=seconds))
    except Exception as exc:
        logger.warning("Redis cooldown unavailable: {}", type(exc).__name__)
        return True


async def _cache_episode(key: str, alert_id: int | None) -> None:
    redis = EventBus.get()._pub
    if redis is None:
        return
    try:
        if alert_id is None:
            await redis.delete(f"sentinel:active:{key}", f"sentinel:cooldown:{key}")
        else:
            await redis.set(f"sentinel:active:{key}", alert_id, ex=int(STALE.total_seconds()))
    except Exception as exc:
        logger.warning("Redis incident cache unavailable: {}", type(exc).__name__)


async def _queue(session: AsyncSession, alert: Alert) -> None:
    from sentinel.services.notifications.outbox import queue_incident

    await session.flush()
    await queue_incident(session, alert)


async def review(
    session: AsyncSession, alert: Alert, status: str, actor: str, note: str | None = None,
) -> Alert:
    """Caller owns the transaction and has locked the alert with FOR UPDATE."""
    if status == alert.status:
        return alert
    if status not in TRANSITIONS.get(alert.status, set()):
        raise ValueError("Замечание уже обработано. Обновите карточку.")
    now = datetime.now(UTC)
    alert.status = status
    alert.acknowledged = True
    if alert.acknowledged_at is None:
        alert.acknowledged_at = now
        alert.acknowledged_by = actor
    if status in {"resolved", "false_positive"}:
        alert.resolved_at = now
        alert.resolved_by = actor
    if note is not None:
        alert.resolution_note = note
    session.add(AlertReview(
        alert_id=alert.id, status=status, actor=actor, note=note, reviewed_at=now,
    ))
    await _queue(session, alert)
    return alert


async def _verify(event: SentinelEvent, jpeg: bytes) -> dict:
    try:
        from sentinel.services.ai.vlm import verify

        async with asyncio.timeout(20):
            result = await verify(event, jpeg)
            if result and result.get("status") in {"confirmed", "rejected", "uncertain"}:
                return result
    except Exception as exc:
        logger.warning("Visual verification unavailable: {}", type(exc).__name__)
    return {"status": "uncertain", "reason": "Визуальная проверка недоступна."}


async def guest_arrival(event: SentinelEvent, jpeg: bytes) -> None:
    """An arrival can trigger one visual check. No finding is inferred from missing data."""
    if not cfg.VLM_ENABLED or not jpeg:
        return
    zone_id = str(event.payload.get("zone_id", ""))
    if not await _claim(_key(event.tenant_id, event.camera_id, zone_id, "arrival"), 60):
        return
    policy = await load_policy(event.tenant_id, event.camera_id)
    allowed = [
        code for code, rule in policy["rules"].items()
        if rule["enabled"] and rule["detector_type"] == "vlm"
        and event.payload.get("zone_type") in rule["zone_types"]
    ]
    if not policy["open"] or not allowed:
        return
    trigger = event.model_copy(update={"payload": {**event.payload, "allowed_codes": allowed}})
    verdict = await _verify(trigger, jpeg)
    code = verdict.get("remark_code")
    if verdict["status"] != "confirmed" or code not in allowed:
        return
    finding = event.model_copy(update={"type": EventType.ZONE_VIOLATION, "id": str(uuid4())})
    await _record(finding, jpeg, code, verdict)


async def handle_detection(event: SentinelEvent, jpeg: bytes | None = None) -> None:
    """Direct camera path. Raw bytes never enter Redis or the public event payload."""
    await _record(event, jpeg, TIMERS.get(event.type))


async def handle_bus_alert(event: SentinelEvent) -> None:
    """Edge agents and older readers publish unpersisted alerts to the bus."""
    if "incident_id" in event.payload and "agent_id" not in event.payload:
        return
    await _record(event, None, TIMERS.get(event.type), publish=False)


def _desk_timing(event: SentinelEvent) -> DeskTiming | None:
    if event.type != EventType.STAFF_ABSENT or event.payload.get("zone_type") != "reception":
        return None
    start = event.payload.get("absence_started_ms")
    seconds = event.payload.get("absence_seconds")
    if (type(start) is not int or type(seconds) is not int
            or not 0 <= start <= event.timestamp_ms
            or not 0 <= seconds <= min(2_147_483_647, (event.timestamp_ms - start) // 1000)):
        return None
    return DeskTiming(start, event.timestamp_ms, seconds * 1000)


def _apply_timing(alert: Alert, timing: DeskTiming) -> None:
    alert.absence_started_at = datetime.fromtimestamp(timing.started_ms / 1000, tz=UTC)
    alert.absence_seconds = timing.seconds
    alert.last_seen_at = datetime.fromtimestamp(timing.last_ms / 1000, tz=UTC)


def _desk_since(tenant_id: str, camera_id: str, zone_id: str, start: datetime):
    """Only the latest series at this desk can continue after a period of silence."""
    return select(Alert).where(
        Alert.tenant_id == tenant_id, Alert.camera_id == camera_id,
        Alert.zone_id == (zone_id or None), Alert.remark_code == EMPTY_CODE,
        Alert.created_at >= start,
    ).order_by(Alert.created_at.desc(), Alert.id.desc()).limit(1)


def _expired_desk(alert: Alert, start: datetime) -> bool:
    # Expiry freezes at the final positive sample. A confirmed end has a
    # separate timestamp and must never be treated as a loss of connectivity.
    return (
        alert.absence_started_at == start and alert.active_key is None
        and alert.ended_at is not None and alert.ended_at == alert.last_seen_at
        and alert.status not in {"resolved", "false_positive"}
    )


async def _expire(db: AsyncSession, alert: Alert) -> None:
    """Freeze at the last confirmed sample, including when the camera drops out."""
    alert.ended_at, alert.active_key = alert.last_seen_at, None
    if alert.absence_seconds is not None:
        await _queue(db, alert)


async def _record(
    event: SentinelEvent, jpeg: bytes | None, code: str | None,
    verdict: dict | None = None, *, publish: bool = True,
) -> None:
    observed = datetime.fromtimestamp(event.timestamp_ms / 1000, tz=UTC)
    timing = _desk_timing(event) if publish and code == EMPTY_CODE else None
    start = datetime.fromtimestamp(timing.started_ms / 1000, UTC) if timing else None
    now = datetime.now(UTC)
    if observed > now + timedelta(seconds=10):
        return
    zone_id = str(event.payload.get("zone_id") or "")[:64]
    key = _key(event.tenant_id, event.camera_id, zone_id, code or event.type)
    if not await _claim(key, 3):
        return

    # Avoid a network request on continuations, outside business hours, or while
    # holding a row lock. Re-check the current policy when committing below.
    if cfg.VLM_ENABLED and code in TIMERS.values() and jpeg:
        async with AsyncSessionLocal() as db:
            if start is not None:
                # The desk clock survives skipped frames longer than the SQL freshness window.
                prior = await db.scalar(_desk_since(event.tenant_id, event.camera_id, zone_id, start))
                needs_verification = prior is None
            else:
                seen = await db.scalar(select(Alert.last_seen_at).where(Alert.active_key == key))
                needs_verification = not seen or observed - seen > STALE
        if needs_verification:
            policy = await load_policy(event.tenant_id, event.camera_id)
            if not policy["open"] or not policy["rules"].get(code, {}).get("enabled"):
                return
            verdict = await _verify(event, jpeg)

    async with AsyncSessionLocal() as db, db.begin():
        # Serialize first inserts across replicas, even when Redis is down.
        tenant = await db.scalar(select(Tenant).where(Tenant.id == event.tenant_id).with_for_update())
        if not tenant or not tenant.is_active:
            return
        rule = None
        if code:
            rule = (await effective_rules(db, event.tenant_id, event.camera_id)).get(code)
            if not rule or not rule["enabled"]:
                return
            if rule["schedule_policy"] == "working_hours" and not is_open(tenant, observed):
                return
            zone_type = event.payload.get("zone_type")
            if zone_type and zone_type not in rule["zone_types"]:
                return
        source = _key(event.tenant_id, event.id)
        if await db.scalar(select(Alert.id).where(Alert.source_event_id == source)):
            return
        active = await db.scalar(select(Alert).where(Alert.active_key == key).with_for_update())
        if active and active.last_seen_at:
            if observed <= active.last_seen_at:
                return
            same_clock = start is not None and active.absence_started_at == start
            if same_clock and active.status in {"resolved", "false_positive"}:
                return
            if not same_clock and observed - active.last_seen_at > STALE:
                if start is not None and start <= active.last_seen_at:
                    return
                await _expire(db, active)
                await db.flush()
                active = None

        if not active and start is not None:
            # cleanup_once may have released the active key. Match the exact
            # millisecond clock before inserting, under the same tenant lock.
            previous = await db.scalar(
                _desk_since(event.tenant_id, event.camera_id, zone_id, start).with_for_update()
            )
            if previous:
                if (not _expired_desk(previous, start) or observed <= previous.last_seen_at
                        or now - observed > STALE):
                    return
                active = previous

        if active:
            alert = active
            if alert.absence_started_at is not None:
                # Another reader or a restarted timer must not overwrite this series.
                if (not timing or timing.started_ms != round(alert.absence_started_at.timestamp() * 1000)
                        or timing.seconds < (alert.absence_seconds or 0)):
                    return
                _apply_timing(alert, timing)
                alert.active_key, alert.ended_at = key, None
            else:
                alert.last_seen_at = observed
        else:
            fallback = "high" if event.type == EventType.FRAUD_ALERT else "medium"
            person_id = None
            if event.person_id:
                person_id = await db.scalar(select(Person.id).where(
                    Person.tenant_id == tenant.id, Person.id == event.person_id,
                ))
            # A seated guest may already have been greeted and invited to wait
            # (§ 3.1.6). A still image cannot establish the phase of a visit.
            waiting = (
                event.type == EventType.CLIENT_UNATTENDED
                and event.payload.get("zone_type") == "waiting"
            )
            disputed = waiting or bool(verdict and verdict["status"] != "confirmed")
            alert = Alert(
                tenant_id=tenant.id, camera_id=event.camera_id[:64], location_id=event.location_id[:64],
                type=event.type, person_id=person_id, source_event_id=source, active_key=key,
                severity=rule["severity"] if rule else fallback,
                description=(
                    "Гость остаётся в зоне ожидания. Уточните, встретили ли его ранее."
                    if waiting else str(event.payload.get("description") or (
                        rule["description"] if rule else event.type
                    ))
                ),
                title=rule["title"] if rule else None,
                chapter=rule["chapter"] if rule else None,
                source_ref=rule["source_ref"] if rule else None,
                remark_code=code, action=rule["action_hint"] if rule else None,
                score_penalty=rule["score_penalty"] if rule else 0,
                zone_id=zone_id or None, zone_name=str(event.payload.get("zone_name") or "")[:255] or None,
                vlm_verdict=verdict, status="disputed" if disputed else "new",
                created_at=observed, last_seen_at=observed,
            )
            if timing:
                _apply_timing(alert, timing)
            db.add(alert)
            await db.flush()
            if jpeg:
                await attach_photo(alert, jpeg)
        fresh = datetime.now(UTC) - observed <= STALE
        notify = fresh and alert.status == "new" and (not rule or is_open(tenant, datetime.now(UTC)))
        if notify or (fresh and alert.absence_seconds is not None and alert.status == "acknowledged"):
            await _queue(db, alert)

    if fresh:
        await _cache_episode(key, alert.id)
    if active:
        return
    if notify:
        if publish:
            payload = {**event.payload, "incident_id": alert.id, "severity": alert.severity,
                       "remark_code": code, "description": alert.description, "action": alert.action,
                       "chapter": alert.chapter, "source_ref": alert.source_ref, "title": alert.title, "snapshot_url": alert.snapshot_url}
            await EventBus.get().publish(event.model_copy(update={"payload": payload}))
        try:
            from sentinel.services.push import deliver

            await deliver(alert)
        except Exception as exc:
            logger.warning("Could not start web push: {}", type(exc).__name__)


async def end_detection(
    tenant_id: str, camera_id: str, zone_id: str, remark_code: str,
    *, final: DeskTiming | None = None,
) -> None:
    """Ending an observation stops escalation without impersonating a human reviewer."""
    key = _key(tenant_id, camera_id, zone_id, remark_code)
    async with AsyncSessionLocal() as db, db.begin():
        alert = await db.scalar(select(Alert).where(Alert.active_key == key).with_for_update())
        if not alert and final and remark_code == EMPTY_CODE:
            start = datetime.fromtimestamp(final.started_ms / 1000, UTC)
            alert = await db.scalar(_desk_since(tenant_id, camera_id, zone_id, start).with_for_update())
            if alert and not _expired_desk(alert, start):
                return
        if alert:
            if final and alert.absence_started_at is not None:
                if final.started_ms != round(alert.absence_started_at.timestamp() * 1000):
                    return
                if (alert.last_seen_at and final.last_ms >= round(alert.last_seen_at.timestamp() * 1000)
                        and final.seconds >= (alert.absence_seconds or 0)):
                    _apply_timing(alert, final)
            alert.active_key = None
            alert.ended_at = datetime.now(UTC)
            if alert.absence_started_at and alert.ended_at == alert.last_seen_at:
                # Reserve exact equality for _expire, including with a coarse clock.
                alert.ended_at += timedelta(microseconds=1)
            await _queue(db, alert)
    await _cache_episode(key, None)


async def cleanup_once() -> None:
    cutoff = evidence_cutoff()
    async with AsyncSessionLocal() as db, db.begin():
        expired = await db.scalars(select(Alert).where(
            Alert.active_key.is_not(None), Alert.last_seen_at < datetime.now(UTC) - STALE,
        ).with_for_update(skip_locked=True))
        for alert in expired:
            await _expire(db, alert)
        await db.execute(update(Alert).where(
            Alert.snapshot_key.is_not(None), Alert.created_at <= cutoff,
        ).values(snapshot_key=None, snapshot_url=None))
    await asyncio.to_thread(purge_expired_files, cutoff)


async def cleanup_loop() -> None:
    from sentinel.services.analytics.desk_metrics import purge_old_checks

    while True:
        try:
            await cleanup_once()
            await purge_old_checks()
        except Exception as exc:
            logger.error("Incident cleanup failed: {}", type(exc).__name__)
        await asyncio.sleep(60)
