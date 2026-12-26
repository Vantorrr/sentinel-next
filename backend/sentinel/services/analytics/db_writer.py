"""
DB Writer — persists business events from EventBus → PostgreSQL.

Handles: CLIENT_ENTERED, PERSON_LOST, FACE_IDENTIFIED, FRAUD_ALERT, LLM_SUMMARY.
Runs as background asyncio task. Errors logged, never crash the service.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.events import EventBus, EventType, SentinelEvent
from sentinel.db.base import AsyncSessionLocal
from sentinel.services.analytics.incidents import ALERT_EVENTS, handle_bus_alert
from sentinel.db.models.person import NarrativeSummary, Person, Visit


class DBWriter:
    def __init__(self) -> None:
        self._bus = EventBus.get()
        self._open_visits: dict[tuple[str, str, str], int] = {}

    async def run(self) -> None:
        q = self._bus.subscribe()
        logger.info("📝 DBWriter started — persisting events to PostgreSQL")
        try:
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=10.0)
                    asyncio.create_task(self._handle(event))
                except TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass
        finally:
            self._bus.unsubscribe(q)

    async def _handle(self, event: SentinelEvent) -> None:
        try:
            if event.type in ALERT_EVENTS:
                await handle_bus_alert(event)
                return
            async with AsyncSessionLocal() as session:
                if event.type == EventType.CLIENT_ENTERED:
                    await self._on_entered(session, event)
                elif event.type == EventType.PERSON_LOST:
                    await self._on_lost(session, event)
                elif event.type == EventType.FACE_IDENTIFIED:
                    await self._on_identified(session, event)
                elif event.type == EventType.LLM_SUMMARY:
                    await self._on_summary(session, event)
                await session.commit()
        except Exception as exc:
            logger.error("DBWriter failed for {}: {}", event.type, type(exc).__name__)

    async def _on_entered(self, session: AsyncSession, event: SentinelEvent) -> None:
        track_id = event.track_id or str(uuid.uuid4())
        person_id = None
        if event.person_id:
            person_id = await session.scalar(select(Person.id).where(
                Person.id == event.person_id, Person.tenant_id == event.tenant_id,
            ))
        visit = Visit(
            tenant_id=event.tenant_id,
            person_id=person_id,
            location_id=event.location_id,
            camera_id=event.camera_id,
            track_id=track_id,
            entered_at=datetime.fromtimestamp(event.timestamp_ms / 1000, tz=timezone.utc),
        )
        session.add(visit)
        await session.flush()
        self._open_visits[event.tenant_id, event.camera_id, track_id] = visit.id

    async def _on_lost(self, session: AsyncSession, event: SentinelEvent) -> None:
        track_id = event.track_id or ""
        visit_id = self._open_visits.pop((event.tenant_id, event.camera_id, track_id), None)
        if visit_id is None:
            return
        dwell = float(event.payload.get("dwell_seconds", 0))
        left_at = datetime.fromtimestamp(event.timestamp_ms / 1000, tz=timezone.utc)
        await session.execute(
            update(Visit).where(Visit.id == visit_id, Visit.tenant_id == event.tenant_id).values(left_at=left_at, dwell_seconds=dwell)
        )

    async def _on_identified(self, session: AsyncSession, event: SentinelEvent) -> None:
        if not event.person_id:
            return
        person = await session.scalar(select(Person).where(
            Person.id == event.person_id, Person.tenant_id == event.tenant_id,
        ).with_for_update())
        if person is None:
            # Unknown or unowned IDs in an edge event cannot enroll a person.
            return
        person.visit_count += 1
        person.last_seen = datetime.fromtimestamp(event.timestamp_ms / 1000, tz=timezone.utc)

        track_id = event.track_id or ""
        visit_id = self._open_visits.get((event.tenant_id, event.camera_id, track_id))
        if visit_id:
            await session.execute(
                update(Visit).where(Visit.id == visit_id, Visit.tenant_id == event.tenant_id).values(person_id=event.person_id)
            )

    async def _on_summary(self, session: AsyncSession, event: SentinelEvent) -> None:
        summary = NarrativeSummary(
            tenant_id=event.tenant_id,
            location_id=event.location_id,
            narrative=str(event.payload.get("narrative", "")),
            occupancy=int(event.payload.get("occupancy", 0)),
            mood=str(event.payload.get("mood", "нейтральное")),
            alerts_json=json.dumps(event.payload.get("alerts", []), ensure_ascii=False),
            insights_json=json.dumps(event.payload.get("insights", []), ensure_ascii=False),
        )
        session.add(summary)
