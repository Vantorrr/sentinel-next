"""One interpretation of local hours and rule overrides for CV, reports and delivery."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.redbook import RedbookRule, TenantRuleConfig
from sentinel.db.models.tenant import Tenant

TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
DAYS = {str(day) for day in range(7)}


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timezone: str = Field(max_length=64)
    closed: bool
    schedule: dict[str, list[tuple[str, str]]]

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Укажите часовой пояс IANA.") from exc
        return value

    @field_validator("schedule")
    @classmethod
    def validate_intervals(cls, value):
        if set(value) != DAYS:
            raise ValueError("Укажите все дни недели от 0 до 6. Для выходного передайте [].")
        for intervals in value.values():
            previous = "00:00"
            for start, end in intervals:
                if not TIME.fullmatch(start) or not (end == "24:00" or TIME.fullmatch(end)):
                    raise ValueError("Укажите время в формате ЧЧ:ММ.")
                if not previous <= start < end:
                    raise ValueError("Упорядочите интервалы. Ночную смену разделите по полуночи.")
                previous = end
        return value


class RuleChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    params_json: dict[str, int] = Field(default_factory=dict)

    @field_validator("params_json")
    @classmethod
    def validate_thresholds(cls, value: dict[str, int]) -> dict[str, int]:
        valid = {"max_wait_seconds", "max_absence_seconds"}
        if not value.keys() <= valid or any(not 1 <= seconds <= 86400 for seconds in value.values()):
            raise ValueError("Допустимы пороги ожидания и отсутствия от 1 до 86400 секунд.")
        return value


def is_open(tenant: Tenant, now: datetime) -> bool:
    if tenant.closed or not tenant.is_active:
        return False
    local = now.astimezone(ZoneInfo(tenant.timezone))
    clock = local.strftime("%H:%M")
    return any(start <= clock < end for start, end in tenant.schedule[str(local.weekday())])


async def effective_rules(
    session: AsyncSession, tenant_id: str | None, camera_id: str | None = None,
) -> dict[str, dict]:
    """Network defaults, then salon, then camera. Restore inheritance by deleting the override."""
    rules = (await session.scalars(select(RedbookRule).order_by(RedbookRule.code))).all()
    result = {
        rule.code: {
            "code": rule.code,
            "chapter": rule.chapter,
            "source_ref": rule.source_ref,
            "title": rule.title,
            "description": rule.description,
            "action_hint": rule.action_hint,
            "severity": rule.severity,
            "score_penalty": rule.score_penalty,
            "detector_type": rule.detector_type,
            "zone_types": rule.zone_types,
            "params_json": rule.params_json,
            "schedule_policy": rule.schedule_policy,
            "enabled": rule.enabled,
            "scope": "network",
        }
        for rule in rules
    }
    if tenant_id is None:
        return result
    config = TenantRuleConfig
    stmt = (
        select(config)
        .where(
            config.tenant_id == tenant_id,
            or_(config.camera_id.is_(None), config.camera_id == camera_id),
        )
        .order_by(config.camera_id.nulls_first())
    )
    for row in await session.scalars(stmt):
        current = result[row.code]
        current.update(
            enabled=row.enabled,
            params_json={**current["params_json"], **row.params_json},
            scope="camera" if row.camera_id else "salon",
        )
    return result


async def load_policy(tenant_id: str, camera_id: str) -> dict:
    async with AsyncSessionLocal() as session:
        tenant = await session.get(Tenant, tenant_id)
        if not tenant or not is_open(tenant, datetime.now(UTC)):
            return {"open": False, "rules": {}}
        return {"open": True, "rules": await effective_rules(session, tenant_id, camera_id)}
