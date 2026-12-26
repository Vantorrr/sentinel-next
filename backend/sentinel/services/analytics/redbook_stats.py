"""Aggregate complete periods independently of the paginated incident feed."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime

from sqlalchemy import Date, cast, extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models.person import Alert
from sentinel.db.models.tenant import Tenant

EXCLUDED = ("false_positive", "disputed")


class Totals:
    def __init__(self) -> None:
        self.total = self.critical = self.penalty = self.responses = 0
        self.response_time = 0.0

    def add(self, row) -> None:
        self.total += row.count
        self.critical += row.count if row.severity == "critical" else 0
        self.penalty += row.penalty
        self.response_time += float(row.seconds or 0)
        self.responses += row.responses

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "critical": self.critical,
            "score": max(0, 100 - self.penalty),
            "avg_response_seconds": (
                round(self.response_time / self.responses, 1) if self.responses else None
            ),
        }


class Stats:
    def __init__(self) -> None:
        self.totals = Totals()
        self.daily: dict[str, Totals] = defaultdict(Totals)
        self.chapters: Counter[str] = Counter()
        self.reviews: dict[str, Counter] = defaultdict(Counter)

    def add(self, row) -> None:
        self.reviews[row.remark_code][row.status] += row.count
        if row.status not in EXCLUDED:
            self.totals.add(row)
            self.daily[row.day.isoformat()].add(row)
            self.chapters[row.chapter] += row.count

    def to_dict(self) -> dict:
        precision = {}
        for code, reviews in self.reviews.items():
            n = reviews["resolved"] + reviews["false_positive"]
            precision[code] = round(reviews["resolved"] / n, 4) if n else None
        return {
            **self.totals.to_dict(),
            "pending_review": sum(counts["disputed"] for counts in self.reviews.values()),
            "precision": precision,
            "chapters": dict(self.chapters.most_common()),
            "daily": [{"date": date, **self.daily[date].to_dict()} for date in sorted(self.daily)],
        }


async def aggregate(
    db: AsyncSession, start: datetime, end: datetime, tenant_id: str | None,
) -> tuple[Stats, dict[str, Stats]]:
    day = cast(func.timezone(Tenant.timezone, Alert.created_at), Date)
    response = extract("epoch", Alert.acknowledged_at - Alert.created_at)
    stmt = (
        select(
            Alert.tenant_id, day.label("day"), Alert.remark_code, Alert.chapter,
            Alert.status, Alert.severity, func.count().label("count"),
            func.sum(Alert.score_penalty).label("penalty"),
            func.sum(response).filter(response >= 0).label("seconds"),
            func.count().filter(response >= 0).label("responses"),
        )
        .join(Tenant, Tenant.id == Alert.tenant_id)
        .where(
            Alert.remark_code.is_not(None), Alert.created_at >= start,
            Alert.created_at < end, Tenant.is_active.is_(True),
        )
        .group_by(Alert.tenant_id, day, Alert.remark_code, Alert.chapter, Alert.status, Alert.severity)
    )
    if tenant_id is not None:
        stmt = stmt.where(Alert.tenant_id == tenant_id)
    all_salons = Stats()
    by_salon: dict[str, Stats] = defaultdict(Stats)
    for row in await db.execute(stmt):
        all_salons.add(row)
        by_salon[row.tenant_id].add(row)
    return all_salons, by_salon
