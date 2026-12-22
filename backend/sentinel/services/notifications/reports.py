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
from sentinel.services.notifications.cards import (
    desk_seconds, dismissed_desk, duration, observation, review_label, safe, utc,
)
from sentinel.services.notifications.outbox import FRESH, queue_text


def cameras_by_salon() -> dict[str, list[dict]]:
    from sentinel.pipeline.manager import get_manager

    groups = defaultdict(list)
    for camera in get_manager().list_cameras():
        if camera.get("enabled", True):
            groups[camera["tenant_id"]].append(camera)
    return groups


def _read_time(raw: str | datetime | None, now: datetime) -> datetime | None:
    if not raw:
        return None
    try:
        stamp = utc(raw if isinstance(raw, datetime) else datetime.fromisoformat(raw))
        return stamp if stamp <= now + timedelta(seconds=5) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _fresh(camera: dict, now: datetime) -> bool:
    stamp = _read_time(camera.get("last_frame_at"), now)
    return bool(camera.get("stream_status") == "online" and camera.get("running", True)
                and stamp and now - stamp <= FRESH)


def _analyzing(cam: dict, now: datetime) -> bool:
    return (_fresh(cam, now) and cam.get("analysis_active", True)
            and cam.get("analysis_status") in {"ready", "zones_only"})


def _checked(cam: dict, now: datetime) -> datetime | None:
    stamp = _read_time(cam.get("last_rule_check_at"), now)
    if _analyzing(cam, now) and cam.get("rules_active", True) and stamp and now - stamp <= FRESH:
        return stamp
    return None


def has_checks(cameras: list[dict], now: datetime) -> bool:
    return any(_checked(cam, now) for cam in cameras)


def _desk_status(cam: dict, now: datetime) -> str | None:
    """Report only the observation in the last checked frame, never wall-clock time."""
    timer = cam.get("reception_timer")
    if not isinstance(timer, dict):
        return None
    state = timer.get("state")
    if state == "paused" or not _checked(cam, now):
        return "Стойка · нет свежих проверок, отсчёт на паузе."
    if state == "occupied":
        return "Стойка · ИИ видит сотрудника, отсчёт не идёт."
    if state == "uncertain":
        return "Стойка может быть занята · отсутствие не засчитывается."
    if state not in ("counting", "confirmed"):
        return None
    seconds, threshold, samples = (timer.get(k) for k in ("observed_sec", "threshold_sec", "samples"))
    if not all(type(v) in (float, int) and 0 <= v < 1_000_000_000 for v in (seconds, threshold, samples)):
        return None
    observed, limit = duration(int(seconds)), duration(int(threshold))
    if state == "confirmed":
        reason = f"ИИ не видит сотрудника {observed} · порог {limit}"
    elif seconds < threshold:
        reason = f"сотрудника не видно · {observed} из {limit}"
    else:
        reason = f"{observed} · для подтверждения нужны новые проверки"
    return f"Стойка · {reason} · проверок {int(samples)}."


def _camera_lines(
    tenant: Tenant, cameras: list[dict], now: datetime, *, details: bool,
) -> list[str]:
    zone = ZoneInfo(tenant.timezone)
    lines = [f"✅ Бот подключён · {now.astimezone(zone):%H:%M} по времени салона"]
    if not cameras:
        return lines + ["Нет подключённых камер. Проверьте раздел «Камеры» в кабинете."]
    total = len(cameras)
    fresh = sum(_fresh(cam, now) for cam in cameras)
    active = sum(_analyzing(cam, now) for cam in cameras)
    checks = [stamp for cam in cameras if (stamp := _checked(cam, now))]
    lines.extend([
        f"📷 Свежий кадр за {int(FRESH.total_seconds())} с · {fresh} из {total} камер",
        f"ИИ анализирует · {active} из {total} камер",
        (f"📕 Проверка правил · {len(checks)} из {total} камер · "
         f"{max(checks).astimezone(zone):%H:%M:%S}") if checks else "📕 Сейчас нет свежих проверок правил",
    ])
    statuses = {
        "offline": "Нет связи с камерой", "timeout": "Ждём новый снимок от Hik-Connect",
        "connecting": "Ждём первый кадр", "encrypted": "Снимок зашифрован",
        "unreachable": "Камера недоступна", "online": "Нет свежего кадра",
    }
    analysis = {
        "ready": "ИИ работает", "zones_only": "ИИ ищет людей",
        "starting": "ИИ запускается", "unavailable": "ИИ недоступен", "error": "Ошибка анализа",
    }
    timeouts = 0
    missing_snapshots = False
    retries = []
    latest = None
    for i, cam in enumerate(cameras):
        stamp = _read_time(cam.get("last_frame_at"), now)
        if stamp and (not latest or stamp > latest):
            latest = stamp
        status = cam.get("stream_status")
        label = statuses.get(status, "Статус камеры неизвестен")
        if _fresh(cam, now):
            label = analysis.get(cam.get("analysis_status"), "Кадр получен, статус ИИ неизвестен")
            if not _analyzing(cam, now) and cam.get("analysis_status") in {"ready", "zones_only"}:
                label = "Нет свежего результата ИИ"
            if _checked(cam, now):
                label += " · правила проверяются"
            elif cam.get("zones_configured") is False:
                label += " · зоны не размечены"
        elif "OPEN000555" in str(cam.get("last_error")):
            timeouts += 1
            label = ("В сети, снимок не получен" if cam.get("hik_channel_online") is True
                     else "Таймаут снимка")
        elif status == "offline" and cam.get("hik_channel_online") is False:
            label = "Канал офлайн в Hik-Connect"
        if "OPEN000556" in str(cam.get("last_error")):
            missing_snapshots = True
            label += " · OPEN000556"
        delay = cam.get("retry_in_sec")
        if type(delay) is int and delay > 0:
            retries.append(delay)
        if details and i < 12:
            channel = cam.get("hik_channel")
            prefix = f"Канал {channel}" if type(channel) is int else f"Камера {i + 1}"
            name = str(cam.get("name") or "")
            if name and "://" not in name:
                prefix += f" · {safe(name, 44)}"
            lines.append(f"\n<b>{prefix}</b> · {label}")
            if stamp:
                lines.append(f"Последний снимок · {stamp.astimezone(zone):%d.%m %H:%M:%S}")
            if desk := _desk_status(cam, now):
                lines.append(desk)
    if details and not latest:
        lines.append("Последний снимок · нет данных")
    if details and total > 12:
        lines.append(f"Ещё {total - 12} камер в кабинете.")
    if not details:
        lines.append(f"Последний снимок · {latest.astimezone(zone):%d.%m %H:%M:%S}"
                     if latest else "Последний снимок · нет данных")
    if timeouts:
        lines.append("\n⚠️ Регистратор не передал снимок · OPEN000555")
    if missing_snapshots:
        lines.append("\nOPEN000556 · Hik-Connect не выдал новый снимок. Просмотр видео может работать.")
    if retries:
        lines.append(f"Ближайший автоматический повтор через {min(retries)} с.")
    elif timeouts or missing_snapshots:
        lines.append("Система автоматически повторит запрос снимка.")
    if fresh < total:
        lines.append("На камерах без свежих снимков контроль приостановлен. За сбой штрафов нет.")
        if timeouts:
            lines.append("Проверьте изображение на регистраторе и в Hik-Connect.")
        elif any(c.get("stream_status") == "offline" and c.get("hik_channel_online") is False for c in cameras):
            lines.append("Проверьте питание камер и связь с регистратором.")
        elif not retries and not missing_snapshots:
            lines.append("Проверяем поступление новых кадров автоматически.")
    if active < fresh:
        lines.append("Для камер с кадром без анализа проверьте статус ИИ в кабинете.")
    if active and not checks:
        lines.append("Проверьте часы работы салона, разметку зон и включённые правила.")
    return lines


def camera_status(tenant: Tenant, now: datetime | None = None) -> str:
    cameras = cameras_by_salon().get(tenant.id, [])
    lines = [f"<b>{safe(tenant.name)}</b>"]
    lines.extend(_camera_lines(tenant, cameras, now or datetime.now(UTC), details=True))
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
    zone = ZoneInfo(tenant.timezone)
    for alert in await db.scalars(stmt.order_by(Alert.created_at.desc()).limit(12)):
        local = utc(alert.created_at).astimezone(zone)
        lines.append(f"\n№{alert.id} · {local:%d.%m %H:%M} · {review_label(alert)}")
        if desk_seconds(alert) is not None or dismissed_desk(alert):
            lines.append(safe(alert.zone_name or "Ресепшен", 45))
        else:
            lines.append(safe(alert.description or alert.type, 130))
        if detail := observation(alert, zone):
            lines.append(detail)
    if len(lines) == 1:
        lines.append("Замечаний нет")
        if not has_checks(cameras_by_salon().get(tenant.id, []), datetime.now(UTC)):
            lines.append("Сейчас нет свежих проверок правил. Состояние камер и ИИ — /status.")
    return "\n".join(lines)


async def digest(db: AsyncSession, tenant: Tenant, now: datetime, narrative: bool = False) -> str:
    start = now.astimezone(ZoneInfo(tenant.timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
    today = (await aggregate(db, start, now, tenant.id))[0].to_dict()
    yesterday = (await aggregate(db, start - timedelta(days=1), start, tenant.id))[0].to_dict()
    cameras = cameras_by_salon().get(tenant.id, [])
    active = has_checks(cameras, now)
    response = today["avg_response_seconds"]
    score = "Нет данных для оценки"
    if today["total"] or active:
        score = f"Красная книга · {today['score']}/100"
        if yesterday["total"]:
            diff = today["score"] - yesterday["score"]
            score += f" ({diff:+d} ко вчерашнему дню)"
    lines = [
        f"📕 <b>{safe(tenant.name)}</b> · {start:%d.%m}",
        *_camera_lines(tenant, cameras, now, details=False),
        "",
        score,
        f"Замечаний {today['total']} · критичных {today['critical']}",
        f"Средняя реакция {response:.0f} с" if response is not None else "Нет данных о реакции",
    ]
    lines.extend(f"• {safe(chapter or 'Без главы')} · {count}"
                 for chapter, count in list(today["chapters"].items())[:8])
    if narrative and active:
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
        if not stats.total and not has_checks(coverage.get(tenant.id, []), now):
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
            text = camera_status(tenant, now) if kind == "morning" else await digest(db, tenant, now)
            for target in recipients:
                await queue_text(db, target, tenant.id, kind, f"{tenant.id}:{day}", text)

        local = now.astimezone(ZoneInfo("Europe/Moscow"))
        network = [t for t in targets if t.tenant_id is None and t.role == "owner"]
        if network and local.hour == 21 and local.minute >= 55:
            text = await ranking(db, now)
            for target in network:
                await queue_text(db, target, None, "ranking", str(local.date()), text)
