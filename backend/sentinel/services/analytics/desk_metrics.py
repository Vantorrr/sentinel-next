"""Persist observations independently of whether a timer fired or a card was sent."""

import asyncio
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import delete, literal, select
from sqlalchemy.dialects.postgresql import insert

from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.camera import CameraRecord
from sentinel.db.models.desk_metrics import DeskCheck

RETENTION = timedelta(days=14)
_pending: set[asyncio.Task[None]] = set()
_MAX_PENDING = 4


async def _write(
    tenant_id: str, camera_id: str, timestamp_ms: int, state: str, gap: bool, veto: bool,
) -> None:
    try:
        checked_at = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC)
        now = datetime.now(UTC)
        if not now - RETENTION <= checked_at <= now + timedelta(seconds=5):
            return
        # A detached reader cannot write into another salon after camera reassignment.
        source = select(
            CameraRecord.tenant_id, CameraRecord.id, literal(checked_at),
            literal(state), literal(gap), literal(veto),
        ).where(
            CameraRecord.id == camera_id, CameraRecord.tenant_id == tenant_id, CameraRecord.enabled.is_(True),
        )
        stmt = insert(DeskCheck).from_select(
            ["tenant_id", "camera_id", "checked_at", "state", "gap", "veto"], source,
        ).on_conflict_do_nothing()
        async with asyncio.timeout(2), AsyncSessionLocal.begin() as db:
            await db.execute(stmt)
    except Exception as exc:
        logger.warning("Skipped reception metric ({})", type(exc).__name__)


async def record_check(
    tenant_id: str, camera_id: str, timestamp_ms: int, state: str, gap: bool, veto: bool,
) -> None:
    """Keep SQL latency out of the inference path. Paused timers are not observations."""
    if state not in {"occupied", "uncertain", "counting", "confirmed"}:
        return
    if len(_pending) >= _MAX_PENDING:
        logger.warning("Reception metrics busy, skipped one observation")
        return
    task = asyncio.create_task(_write(tenant_id, camera_id, timestamp_ms, state, gap, veto))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


async def purge_old_checks() -> None:
    async with AsyncSessionLocal.begin() as db:
        await db.execute(delete(DeskCheck).where(DeskCheck.checked_at < datetime.now(UTC) - RETENTION))
