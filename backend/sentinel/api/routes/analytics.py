"""Analytics, evidence, incident review and Red Book settings."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.auth import TenantContext, get_current_tenant, require_superadmin
from sentinel.db.base import get_db
from sentinel.db.models.camera import CameraRecord
from sentinel.db.models.person import Alert, AlertReview
from sentinel.db.models.redbook import RedbookRule, TenantRuleConfig
from sentinel.db.models.tenant import Tenant
from sentinel.db.queries.analytics import get_latest_summaries, get_occupancy_by_hour, get_visits
from sentinel.services.analytics.evidence import evidence_cutoff, read_photo
from sentinel.services.analytics.incidents import review
from sentinel.services.analytics.redbook_stats import EXCLUDED, Stats, aggregate, score_rows
from sentinel.services.analytics.rules import RuleChange, Schedule, effective_rules

router = APIRouter(prefix="/analytics", tags=["analytics"])
Principal = Annotated[TenantContext, Depends(get_current_tenant)]
Database = Annotated[AsyncSession, Depends(get_db)]


@router.get("/visits")
async def visits(
    tenant: Principal, db: Database,
    start: str = Query(..., description="ISO datetime"),
    end: str = Query(..., description="ISO datetime"),
    category: str = "all", location_id: str | None = None,
) -> list[dict]:
    return await get_visits(db, tenant.tenant_id, start, end, category, location_id)


@router.get("/occupancy")
async def occupancy(
    tenant: Principal, db: Database, date: str = Query(..., description="YYYY-MM-DD"),
    location_id: str | None = None,
) -> list[dict]:
    return await get_occupancy_by_hour(db, tenant.tenant_id, date, location_id)


@router.get("/summaries")
async def summaries(
    tenant: Principal, db: Database, location_id: str | None = None,
    limit: int = Query(20, ge=1, le=500),
) -> list[dict]:
    return await get_latest_summaries(db, tenant.tenant_id, location_id, limit)


def _scope(tenant: TenantContext, requested: str | None) -> str | None:
    if tenant.role == "superadmin":
        return None if requested == "__all__" else requested
    if not tenant.tenant_id or tenant.tenant_id == "__all__" or requested not in (None, tenant.tenant_id):
        raise HTTPException(403, "Нет доступа к салону.")
    return tenant.tenant_id


def _require_admin(tenant: TenantContext) -> None:
    if tenant.role not in {"superadmin", "admin"}:
        raise HTTPException(403, "Изменения доступны администратору.")


async def _salon(
    db: AsyncSession, tenant: TenantContext, requested: str | None, *, lock: bool = False,
) -> Tenant:
    salon_id = _scope(tenant, requested)
    if not salon_id:
        raise HTTPException(422, "Выберите салон.")
    stmt = select(Tenant).where(Tenant.id == salon_id, Tenant.is_active.is_(True))
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if not row:
        raise HTTPException(404, "Салон не найден.")
    return row


async def _camera(db: AsyncSession, salon_id: str | None, camera_id: str | None) -> None:
    if camera_id is not None and not await db.scalar(select(CameraRecord.id).where(
        CameraRecord.id == camera_id, CameraRecord.tenant_id == salon_id,
    )):
        raise HTTPException(404, "Камера салона не найдена.")


def _parse_time(value: str, tz: ZoneInfo) -> datetime:
    # Preserve clients using a raw '+' in an ISO offset, decoded by HTTP as a space.
    try:
        dt = datetime.fromisoformat(value.replace(" ", "+"))
    except ValueError as exc:
        raise HTTPException(422, "Укажите дату в формате ISO 8601.") from exc
    return dt if dt.tzinfo else dt.replace(tzinfo=tz)


async def _period(
    db: AsyncSession, salon_id: str | None, start: str | None, end: str | None,
) -> tuple[datetime, datetime]:
    tz_name = await db.scalar(select(Tenant.timezone).where(Tenant.id == salon_id)) if salon_id else None
    tz = ZoneInfo(tz_name or "Europe/Moscow")
    now = datetime.now(tz)
    lower = _parse_time(start, tz) if start else now.replace(hour=0, minute=0, second=0, microsecond=0)
    upper = _parse_time(end, tz) if end else now
    if lower > upper:
        raise HTTPException(422, "Начало периода позже окончания.")
    return lower.astimezone(UTC), upper.astimezone(UTC)


def _serialize(row: Alert) -> dict:
    public = (
        "id", "tenant_id", "type", "severity", "camera_id", "location_id", "person_id",
        "description", "acknowledged", "created_at", "remark_code", "chapter", "source_ref", "action", "title",
        "zone_id", "zone_name", "status", "resolved_by", "resolved_at", "resolution_note",
        "escalated_level", "acknowledged_by", "acknowledged_at", "last_seen_at", "ended_at",
        "score_penalty", "vlm_verdict", "absence_started_at", "absence_seconds",
    )
    return {
        **{field: getattr(row, field) for field in public},
        "snapshot_url": row.snapshot_url if row.created_at > evidence_cutoff() else None,
    }


def _alert_query(salon_id: str | None):
    stmt = select(Alert)
    return stmt.where(Alert.tenant_id == salon_id) if salon_id is not None else stmt


async def _get_alert(
    db: AsyncSession, tenant: TenantContext, alert_id: int, *, lock: bool = False,
) -> Alert:
    stmt = _alert_query(_scope(tenant, None)).where(Alert.id == alert_id)
    alert = await db.scalar(stmt.with_for_update() if lock else stmt)
    if not alert:
        raise HTTPException(404, "Замечание не найдено.")
    return alert


@router.get("/alerts")
async def alerts(
    tenant: Principal, db: Database,
    start: str | None = None, end: str | None = None, tenant_id: str | None = None,
    severity: str = "all", status: str = "all", camera_id: str | None = None,
    limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
) -> list[dict]:
    salon_id = _scope(tenant, tenant_id)
    lower, upper = await _period(db, salon_id, start, end)
    stmt = _alert_query(salon_id).where(Alert.created_at >= lower, Alert.created_at < upper)
    if severity != "all":
        stmt = stmt.where(Alert.severity == severity)
    if status != "all":
        stmt = stmt.where(Alert.status == status)
    if camera_id:
        stmt = stmt.where(Alert.camera_id == camera_id)
    stmt = stmt.order_by(Alert.created_at.desc(), Alert.id.desc()).offset(offset).limit(limit)
    return [_serialize(row) for row in await db.scalars(stmt)]


@router.get("/alerts/{alert_id}")
async def alert_detail(alert_id: int, tenant: Principal, db: Database) -> dict:
    alert = await _get_alert(db, tenant, alert_id)
    history = await db.scalars(select(AlertReview).where(
        AlertReview.alert_id == alert.id,
    ).order_by(AlertReview.id))
    return {
        **_serialize(alert),
        "history": [{"status": r.status, "actor": r.actor, "note": r.note,
                     "reviewed_at": r.reviewed_at} for r in history],
    }


@router.get("/alerts/{alert_id}/snapshot")
async def snapshot(alert_id: int, tenant: Principal, db: Database) -> Response:
    photo = await read_photo(await _get_alert(db, tenant, alert_id))
    if not photo:
        raise HTTPException(404, "Снимок недоступен или срок хранения истёк.")
    return Response(content=photo, media_type="image/jpeg", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


class ReviewRequest(BaseModel):
    status: Literal["acknowledged", "resolved", "false_positive", "disputed"]
    resolution_note: str | None = Field(default=None, max_length=2000)


@router.patch("/alerts/{alert_id}")
async def review_alert(alert_id: int, body: ReviewRequest, tenant: Principal, db: Database) -> dict:
    _require_admin(tenant)
    alert = await _get_alert(db, tenant, alert_id, lock=True)
    try:
        await review(db, alert, body.status, tenant.user_id, body.resolution_note)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    result = _serialize(alert)
    await db.commit()
    return result


@router.get("/redbook/remarks")
async def redbook_remarks(
    tenant: Principal, db: Database, start: str | None = None, end: str | None = None,
    tenant_id: str | None = None,
) -> dict:
    salon_id = _scope(tenant, tenant_id)
    lower, upper = await _period(db, salon_id, start, end)
    totals, _ = await aggregate(db, lower, upper, salon_id)
    rows = score_rows(lower, upper, salon_id)
    stmt = (
        select(Alert, rows.c.status, rows.c.acknowledged_at).select_from(Alert)
        .join(rows, rows.c.id == Alert.id)
        .join(Tenant, Tenant.id == Alert.tenant_id)
        .where(Tenant.is_active.is_(True), rows.c.status.not_in(EXCLUDED))
        .order_by(Alert.created_at.desc(), Alert.id.desc()).limit(100)
    )
    return {
        **totals.to_dict(), "standard": "Красная книга Вай Тай",
        "remarks": [
            {
                **_serialize(row), "status": decision, "acknowledged_at": reaction,
                "acknowledged": row.acknowledged or reaction is not None,
            }
            for row, decision, reaction in await db.execute(stmt)
        ],
        "note": (
            "Одна серия отсутствия учитывается один раз. Спорные и ложные срабатывания исключены. "
            "Визуальные проверки без штрафа."
        ),
    }


@router.get("/redbook/ranking")
async def ranking(
    db: Database, tenant: Annotated[TenantContext, Depends(require_superadmin)],
    start: str | None = None, end: str | None = None,
) -> list[dict]:
    lower, upper = await _period(db, None, start, end)
    _, groups = await aggregate(db, lower, upper, None)
    salons = await db.execute(select(Tenant.id, Tenant.name).where(
        Tenant.is_active.is_(True), Tenant.id != "legacy",
    ))
    results = [{"tenant_id": row.id, "name": row.name, **groups.get(row.id, Stats()).to_dict()}
               for row in salons]
    return sorted(results, key=lambda row: (-row["score"], row["critical"], row["name"]))


@router.get("/redbook/schedule")
async def salon_hours(tenant: Principal, db: Database, tenant_id: str | None = None) -> Schedule:
    salon = await _salon(db, tenant, tenant_id)
    return Schedule.model_validate(salon, from_attributes=True)


@router.put("/redbook/schedule")
async def set_hours(
    body: Schedule, tenant: Principal, db: Database, tenant_id: str | None = None,
) -> Schedule:
    _require_admin(tenant)
    salon = await _salon(db, tenant, tenant_id, lock=True)
    salon.schedule = body.model_dump(mode="json")["schedule"]
    salon.closed = body.closed
    salon.timezone = body.timezone
    await db.commit()
    return body


@router.get("/redbook/rules")
async def list_rules(
    tenant: Principal, db: Database, tenant_id: str | None = None, camera_id: str | None = None,
) -> list[dict]:
    salon_id = _scope(tenant, tenant_id)
    await _camera(db, salon_id, camera_id)
    from sentinel.core.config import get_settings

    cfg = get_settings()
    rules = await effective_rules(db, salon_id, camera_id)
    visual = bool(cfg.VLM_ENABLED and (cfg.OPENAI_API_KEY or cfg.OPENROUTER_API_KEY))
    return [
        {**rule, "detector_available": rule["detector_type"] != "vlm" or visual}
        for rule in rules.values()
    ]


@router.put("/redbook/rules/{code}")
async def set_rule(
    code: str, body: RuleChange, tenant: Principal, db: Database,
    tenant_id: str | None = None, camera_id: str | None = None,
) -> dict:
    _require_admin(tenant)
    salon = await _salon(db, tenant, tenant_id, lock=True)
    await _camera(db, salon.id, camera_id)
    if not await db.get(RedbookRule, code):
        raise HTTPException(404, "Правило не найдено.")
    thresholds = {"RB-CH3-UNATTENDED": "max_wait_seconds",
                  "RB-CH11-RECEPTION-EMPTY": "max_absence_seconds"}
    if body.params_json and set(body.params_json) != {thresholds.get(code)}:
        raise HTTPException(422, "Порог не соответствует правилу.")
    row = await db.scalar(select(TenantRuleConfig).filter_by(
        tenant_id=salon.id, code=code, camera_id=camera_id,
    ))
    if not row:
        row = TenantRuleConfig(tenant_id=salon.id, code=code, camera_id=camera_id)
        db.add(row)
    row.enabled, row.params_json = body.enabled, body.params_json
    result = (await effective_rules(db, salon.id, camera_id))[code]
    await db.commit()
    return result


@router.delete("/redbook/rules/{code}", status_code=204)
async def inherit_rule(
    code: str, tenant: Principal, db: Database,
    tenant_id: str | None = None, camera_id: str | None = None,
) -> Response:
    _require_admin(tenant)
    salon = await _salon(db, tenant, tenant_id, lock=True)
    await _camera(db, salon.id, camera_id)
    await db.execute(delete(TenantRuleConfig).filter_by(tenant_id=salon.id, code=code, camera_id=camera_id))
    await db.commit()
    return Response(status_code=204)
