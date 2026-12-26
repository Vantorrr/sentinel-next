"""Historical score corrections must not remove evidence or alter manual reviews."""

from datetime import UTC, datetime, timedelta

from sentinel.db.models.person import Alert
from sentinel.services.ai.zone_tracker import EMPTY_CODE
from sentinel.services.analytics.redbook_stats import aggregate
from tests.test_redbook import ALERTS, BOOK, CODE, pilot  # noqa: F401

START = datetime(2026, 12, 25, 8, 30, 31, 676000, tzinfo=UTC)
DAY = {"start": "2026-12-25", "end": "2026-12-26"}


def card(ctx, seconds=185, **overrides):
    fields = dict(
        tenant_id=ctx.salon, camera_id=ctx.camera, zone_id="desk",
        location_id="reception", type="staff.absent", description="Стойка",
        chapter="17", remark_code=EMPTY_CODE, severity="high", score_penalty=5,
        absence_started_at=START, created_at=START + timedelta(seconds=seconds),
    )
    return Alert(**{**fields, **overrides})


async def test_score_matches_detail_and_keeps_raw_cards(pilot):
    first = card(pilot)
    repeat = card(pilot, 270, score_penalty=15, severity="critical", status="acknowledged",
                  acknowledged_at=START + timedelta(seconds=281))
    final = card(pilot, 350, status="resolved", acknowledged_at=START + timedelta(seconds=360))
    async with pilot.sessions.begin() as db:
        db.add_all([first, repeat, final, card(pilot, 375, status="false_positive",
                                             absence_started_at=START + timedelta(seconds=1))])
    stats = (await pilot.client.get(BOOK + "/remarks", params=DAY)).json()
    assert stats["total"] == 1 and stats["critical"] == 0 and stats["score"] == 95
    assert stats["precision"] == {EMPTY_CODE: 0.5}
    assert stats["avg_response_seconds"] == 96
    assert stats["chapters"] == {"17": 1}
    assert stats["daily"] == [dict(date="2026-12-25", total=1, score=95, critical=0, avg_response_seconds=96)]
    row, = stats["remarks"]
    assert row["id"] == first.id and row["score_penalty"] == 5 and row["status"] == "resolved"
    assert row["acknowledged"] and datetime.fromisoformat(row["acknowledged_at"]) == repeat.acknowledged_at
    raw = (await pilot.client.get(ALERTS, params=DAY)).json()
    assert len(raw) == 4 and next(a["status"] for a in raw if a["id"] == first.id) == "new"


async def test_false_positive_wins_only_with_same_series_scope(pilot):
    async with pilot.sessions.begin() as db:
        db.add_all([
            card(pilot), card(pilot, 270, status="resolved"), card(pilot, 350, status="false_positive"),
            card(pilot, zone_id="second"), card(pilot, camera_id="second"),
            card(pilot, absence_started_at=START + timedelta(milliseconds=1)),
            card(pilot, tenant_id=pilot.other, status="resolved"),
            card(pilot, absence_started_at=None), card(pilot, 300, absence_started_at=None),
            card(pilot, remark_code=CODE), card(pilot, 210, remark_code=CODE),
        ])
    async with pilot.sessions() as db:
        _, groups = await aggregate(db, START, START + timedelta(hours=1), None)
    assert groups[pilot.other].to_dict()["score"] == 95
    assert groups[pilot.other].to_dict()["precision"] == {EMPTY_CODE: 1.0}
    stats = (await pilot.client.get(BOOK + "/remarks", params=DAY)).json()
    assert stats["total"] == len(stats["remarks"]) == 7
    assert stats["score"] == 65 and stats["precision"] == {EMPTY_CODE: 0.0, CODE: None}
    assert stats["score"] == groups[pilot.salon].to_dict()["score"]


async def test_cross_midnight_repeats_keep_first_shift_and_apply_later_review(pilot):
    next_day = START + timedelta(days=1)
    async with pilot.sessions.begin() as db:
        db.add_all([
            card(pilot), card(pilot, created_at=next_day),
            card(pilot, zone_id="b"), card(pilot, zone_id="b", created_at=next_day, status="disputed"),
            card(pilot, zone_id="c"), card(pilot, zone_id="c", created_at=next_day, status="false_positive"),
        ])
    day1 = (await pilot.client.get(BOOK + "/remarks", params=DAY)).json()
    assert day1["score"] == 95 and day1["pending_review"] == 1 and day1["total"] == 1
    assert day1["precision"] == {EMPTY_CODE: 0.0}
    day2 = (await pilot.client.get(BOOK + "/remarks", params={
        "start": "2026-12-26", "end": "2026-12-27",
    })).json()
    assert day2["score"] == 100 and not day2["remarks"] and not day2["pending_review"]
    assert not day2["precision"] and not day2["daily"]


async def test_network_precision_and_response_average_use_unique_series(pilot):
    # Use an isolated time range so any existing local test fixtures are irrelevant.
    when = START.replace(year=2098)
    async with pilot.sessions.begin() as db:
        for salon, status, delay in (
            (pilot.salon, "resolved", 10), (pilot.other, "resolved", 50),
        ):
            db.add(card(pilot, tenant_id=salon, created_at=when,
                        status=status, acknowledged_at=when + timedelta(seconds=delay)))
        db.add(card(pilot, created_at=when + timedelta(seconds=80), status="resolved",
                    acknowledged_at=when + timedelta(seconds=110)))
        for seconds in (100, 180):
            db.add(card(pilot, zone_id="b", created_at=when + timedelta(seconds=seconds),
                        status="false_positive"))
    async with pilot.sessions() as db:
        all_salons, _ = await aggregate(db, when, when + timedelta(hours=1), None)
    stats = all_salons.to_dict()
    assert stats["precision"] == {EMPTY_CODE: 0.6667}
    assert stats["total"] == 2 and stats["score"] == 90
    assert stats["avg_response_seconds"] == 30
