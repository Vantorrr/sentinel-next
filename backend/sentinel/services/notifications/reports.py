"""Read-only bot summaries and salon-local scheduled reports."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.notifications import NotificationTarget as Target
from sentinel.db.models.person import Alert, NarrativeSummary
from sentinel.db.models.tenant import Tenant
from sentinel.services.analytics.redbook_stats import aggregate
from sentinel.services.analytics.rules import is_open
from sentinel.services.notifications.cards import STATUS, safe, utc
from sentinel.services.notifications.outbox import queue_text


def cameras_by_salon() -> dict[str, list[dict]]:
    from sentinel.pipeline.manager import get_manager

    groups = defaultdict(list)
    for camera in get_manager().list_cameras():
        if camera.get("enabled", True):
            groups[camera["tenant_id"]].append(camera)
    return groups


def analyzing(cameras: list[dict]) -> int:
    return sum(
        cam.get("stream_status") == "online" and cam.get("running", True)
        and cam.get("analysis_status") in {"ready", "zones_only"}
        for cam in cameras
    )


def camera_status(tenant: Tenant) -> str:
    cameras = cameras_by_salon().get(tenant.id, [])
    statuses = {
        "offline": "Нет связи", "timeout": "Нет ответа",
        "connecting": "Ждём кадр", "encrypted": "Шифрование",
        "unreachable": "Недоступна", "online": "В сети", "demo": "Демо",
    }
    ready = sum(cam.get("stream_status") in ("online", "demo") for cam in cameras)
    lines = [f"📷 <b>{safe(tenant.name)}</b> · в сети {ready}/{len(cameras)}"]
    for camera in cameras[:12]:
        name = camera.get("name") or camera.get("id")
        label = statuses.get(camera.get("stream_status"), "Нет данных")
        error = " · OPEN000555" if "OPEN000555" in str(camera.get("last_error")) else ""
        lines.append(f"{safe(name, 44)} · {label}{error}")
    if not cameras:
        lines.append("Нет подключённых камер")
    return "\n".join(lines)


async def incidents(db: AsyncSession, tenant: Tenant, history: bool) -> str:
    stmt = select(Alert).where(
        Alert.tenant_id == tenant.id,
        Alert.created_at >= datetime.now(UTC) - timedelta(days=7 if history else 1),
    )
    if not history:
        stmt = stmt.where(Alert.status.in_(("new", "acknowledged")))
    period = "История за 7 дней" if history else "Открытые за 24 часа"
    lines = [f"<b>{safe(tenant.name)}</b> · {period}"]
    for alert in await db.scalars(stmt.order_by(Alert.created_at.desc()).limit(12)):
        local = utc(alert.created_at).astimezone(ZoneInfo(tenant.timezone))
        lines.append(f"\n№{alert.id} · {local:%d.%m %H:%M} · {STATUS.get(alert.status)}\n"
                     f"{safe(alert.description or alert.type, 130)}")
    if len(lines) == 1:
        lines.append("Замечаний нет")
    return "\n".join(lines)


async def digest(db: AsyncSession, tenant: Tenant, now: datetime, narrative: bool = False) -> str:
    start = now.astimezone(ZoneInfo(tenant.timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
    today = (await aggregate(db, start, now, tenant.id))[0].to_dict()
    yesterday = (await aggregate(db, start - timedelta(days=1), start, tenant.id))[0].to_dict()
    cameras = cameras_by_salon().get(tenant.id, [])
    active = analyzing(cameras)
    response = today["avg_response_seconds"]
    score = "Нет данных для оценки"
    if today["total"] or active:
        score = f"Красная книга · {today['score']}/100"
        if yesterday["total"]:
            diff = today["score"] - yesterday["score"]
            score += f" ({diff:+d} ко вчерашнему дню)"
    lines = [
        f"📕 <b>{safe(tenant.name)}</b> · {start:%d.%m}",
        f"Сейчас в анализе {active} из {len(cameras)} камер" if cameras else "Нет подключённых камер",
        score,
        f"Замечаний {today['total']} · критичных {today['critical']}",
        f"Средняя реакция {response:.0f} с" if response is not None else "Нет данных о реакции",
    ]
    lines.extend(f"• {safe(chapter or 'Без главы')} · {count}"
                 for chapter, count in list(today["chapters"].items())[:8])
    if narrative:
        last = await db.scalar(select(NarrativeSummary.narrative).where(
            NarrativeSummary.tenant_id == tenant.id, NarrativeSummary.created_at >= start,
        ).order_by(NarrativeSummary.created_at.desc()).limit(1))
        if last:
            lines.append("\n" + safe(last, 500))
    return "\n".join(lines)


async def ranking(db: AsyncSession, now: datetime) -> str:
    """Only for an explicitly authorized network target. Use one reporting period."""
    start = now.astimezone(ZoneInfo("Europe/Moscow")).replace(hour=0, minute=0, second=0, microsecond=0)
    _, totals = await aggregate(db, start, now, None)
    salons = (await db.scalars(select(Tenant).where(Tenant.is_active.is_(True)))).all()
    coverage = cameras_by_salon()
    rows, missing = [], []
    for tenant in salons:
        if tenant.slug == "legacy":
            continue
        stats = totals[tenant.id].totals
        if not stats.total and not analyzing(coverage.get(tenant.id, [])):
            missing.append(tenant.name)
        else:
            rows.append((max(0, 100 - stats.penalty), tenant.name))
    rows.sort(key=lambda item: (-item[0], item[1]))
    lines = [f"📕 <b>Рейтинг сети</b> · {start:%d.%m} МСК"]
    lines.extend(f"{i}. {safe(name, 40)} · {score}" for i, (score, name) in enumerate(rows[:50], 1))
    lines.extend(f"{safe(name, 40)} · нет данных" for name in sorted(missing)[:max(0, 50-len(rows))])
    if len(rows) + len(missing) > 50:
        lines.append(f"Первые 50 из {len(rows) + len(missing)} салонов")
    return "\n".join(lines)


def report_due(tenant: Tenant, now: datetime) -> str | None:
    if not is_open(tenant, now):
        return None
    local = now.astimezone(ZoneInfo(tenant.timezone))
    slots = tenant.schedule[str(local.weekday())]
    minute = local.hour * 60 + local.minute

    def minutes(hhmm: str) -> int:
        return int(hhmm[:2]) * 60 + int(hhmm[3:])

    if minutes(slots[-1][1]) - minute <= 5:
        return "evening"
    if minute - minutes(slots[0][0]) < 5:
        return "morning"
    return None


async def plan_reports(now: datetime) -> None:
    async with AsyncSessionLocal.begin() as db:
        targets = (await db.scalars(select(Target).where(Target.role != "support"))).all()
        salons = {target.tenant_id for target in targets if target.tenant_id}
        for tenant in await db.scalars(select(Tenant).where(Tenant.id.in_(salons))):
            kind = report_due(tenant, now)
            if not kind:
                continue
            roles = {"admin", "manager"} if kind == "morning" else {"manager", "owner"}
            recipients = [t for t in targets if t.tenant_id == tenant.id and t.role in roles]
            if not recipients:
                continue
            day = now.astimezone(ZoneInfo(tenant.timezone)).date()
            text = camera_status(tenant) if kind == "morning" else await digest(db, tenant, now)
            for target in recipients:
                await queue_text(db, target, tenant.id, kind, f"{tenant.id}:{day}", text)

        local = now.astimezone(ZoneInfo("Europe/Moscow"))
        network = [t for t in targets if t.tenant_id is None and t.role == "owner"]
        if network and local.hour == 21 and local.minute >= 55:
            text = await ranking(db, now)
            for target in network:
                await queue_text(db, target, None, "ranking", str(local.date()), text)
