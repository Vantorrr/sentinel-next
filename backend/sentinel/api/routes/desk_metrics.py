"""Tenant-local reception observation counts. These do not measure detector accuracy."""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from sentinel.api.routes.analytics import Database, Principal, _period, _salon
from sentinel.db.models.desk_metrics import DeskCheck
from sentinel.services.analytics.desk_metrics import RETENTION

router = APIRouter(prefix="/analytics", tags=["analytics"])


class DeskChecks(BaseModel):
    frames: int
    occupied: int
    uncertain: int
    not_seen: int
    pauses: int
    vetoes: int
    first_at: datetime | None
    last_at: datetime | None


@router.get("/desk-checks")
async def desk_checks(
    tenant: Principal, db: Database,
    tenant_id: str | None = None, start: str | None = None, end: str | None = None,
) -> DeskChecks:
    salon = await _salon(db, tenant, tenant_id)
    lower, upper = await _period(db, salon.id, start, end)
    if upper - lower > RETENTION:
        raise HTTPException(422, "Выберите период не длиннее 14 дней.")
    now = datetime.now(UTC)
    stmt = select(
        func.count().label("frames"),
        func.count().filter(DeskCheck.state == "occupied").label("occupied"),
        func.count().filter(DeskCheck.state == "uncertain").label("uncertain"),
        func.count().filter(DeskCheck.state.in_(("counting", "confirmed"))).label("not_seen"),
        func.count().filter(DeskCheck.gap).label("pauses"),
        func.count().filter(DeskCheck.veto).label("vetoes"),
        func.min(DeskCheck.checked_at).label("first_at"),
        func.max(DeskCheck.checked_at).label("last_at"),
    ).where(
        DeskCheck.tenant_id == salon.id, DeskCheck.checked_at >= max(lower, now - RETENTION),
        DeskCheck.checked_at < min(upper, now),
    )
    return DeskChecks.model_validate((await db.execute(stmt)).mappings().one())
