"""Read-only bot summaries and salon-local scheduled reports."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.core.config import get_settings
from sentinel.db.base import AsyncSessionLocal
from sentinel.db.models.notifications import NotificationLog as Job
from sentinel.db.models.notifications import NotificationTarget as Target
from sentinel.db.models.person import Alert, NarrativeSummary
from sentinel.db.models.tenant import Tenant
from sentinel.services.analytics.redbook_stats import aggregate
from sentinel.services.analytics.rules import is_open
from sentinel.services.notifications.cards import (
    desk_seconds, dismissed_desk, duration, observation, review_label, safe, utc,
)
from sentinel.services.notifications.outbox import FRESH, queue_text
from sentinel.services.notifications.links import authorized_targets


def _message(blocks: list[str]) -> str:
    """Truncate between HTML blocks only. Count UTF-16 units conservatively."""
    suffix = "Остальные данные — в кабинете."
    body = "\n".join(blocks)
    if len(body.encode("utf-16-le")) <= 2 * 4096:
        return body
    remaining = 4096 - len(suffix)
    for i, block in enumerate(blocks):
        remaining -= len(block.encode("utf-16-le")) // 2 + 1
        if remaining < 0:
            return "\n".join([*blocks[:i], suffix])
    return body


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


def _closed_hours(tenant: Tenant, now: datetime) -> str | None:
    local = now.astimezone(ZoneInfo(tenant.timezone))
    slots = (tenant.schedule or {}).get(str(local.weekday()))
    if slots is None or tenant.is_active is None or is_open(tenant, now):
        return None
    if tenant.closed:
        return "Салон отмечен как закрытый. Проверки сервиса на паузе."
    if not slots:
        return "Сегодня выходной. Проверки сервиса на паузе."
    hours = ", ".join(f"{start}–{end}" for start, end in slots)
    return f"Вне рабочих часов. График на сегодня · {safe(hours, 100)} по времени салона."


def _camera_lines(
    tenant: Tenant, cameras: list[dict], now: datetime, *, details: bool, show_desk: bool = True,
) -> list[str]:
    zone = ZoneInfo(tenant.timezone)
    lines = [f"✅ Бот подключён · {now.astimezone(zone):%H:%M} по времени салона"]
    if not cameras:
        return lines + ["Нет подключённых камер. Проверьте раздел «Камеры» в кабинете."]
    total = len(cameras)
    fresh = sum(_fresh(cam, now) for cam in cameras)
    active = sum(_analyzing(cam, now) for cam in cameras)
    checks = [stamp for cam in cameras if (stamp := _checked(cam, now))]
    closed = _closed_hours(tenant, now) if not checks else None
    rules = closed or "Сейчас нет свежих проверок правил"
    if checks:
        rules = (f"Проверка правил · {len(checks)} из {total} камер · "
                 f"{max(checks).astimezone(zone):%H:%M:%S}")
    lines.extend([
        f"📷 Свежий кадр за {int(FRESH.total_seconds())} с · {fresh} из {total} камер",
        f"ИИ анализирует · {active} из {total} камер",
        f"📕 {rules}",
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
            entry = [f"\n<b>{prefix}</b> · {label}"]
            if stamp:
                entry.append(f"Последний снимок · {stamp.astimezone(zone):%d.%m %H:%M:%S}")
            if show_desk and not closed and (desk := _desk_status(cam, now)):
                entry.append(desk)
                if activity := cam.get("reception_activity"):
                    occupied = activity["occupied"]
                    uncertain = activity["uncertain"]
                    absent = activity["not_seen"]
                    entry.append(
                        f"За {activity['window_minutes']} мин · кадров {occupied + uncertain + absent}\n"
                        f"Сотрудник виден — {occupied}, неясно — {uncertain}, не виден — {absent}. "
                        f"Пауз в проверках — {activity['pauses']}."
                    )
            lines.append("\n".join(entry))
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
    if active and not checks and not closed:
        lines.append("Проверьте часы работы салона, разметку зон и включённые правила.")
    return lines


def camera_status(
    tenant: Tenant, now: datetime | None = None, *, show_desk: bool = True, counts: str = "",
) -> str:
    cameras = cameras_by_salon().get(tenant.id, [])
    lines = [f"<b>{safe(tenant.name)}</b>"]
    if counts:
        lines.append(counts)
    lines.extend(_camera_lines(tenant, cameras, now or datetime.now(UTC), details=True, show_desk=show_desk))
    return _message(lines)


def _review_item(alert: Alert, zone: ZoneInfo) -> str:
    local = utc(alert.created_at).astimezone(zone)
    subject = safe(alert.zone_name or alert.title or "Эпизод", 40)
    label = f"№{alert.id} · {local:%d.%m %H:%M} · {subject}"
    if seconds := desk_seconds(alert):
        label += f" · наблюдение {duration(seconds)}"
    frontend = get_settings().FRONTEND_URL.rstrip("/")
    if frontend.startswith("https://"):
        label += f' · <a href="{escape(frontend)}/?incident={alert.id}">Открыть</a>'
    return label


async def incidents(db: AsyncSession, tenant: Tenant, history: bool) -> str:
    now = datetime.now(UTC)
    stmt = select(Alert).where(
        Alert.tenant_id == tenant.id,
        Alert.created_at >= now - timedelta(days=7 if history else 1),
    ).order_by(Alert.created_at.desc(), Alert.id.desc())
    period = "История за 7 дней" if history else "Замечания за 24 часа"
    lines = [f"<b>{safe(tenant.name)}</b> · {period}"]
    zone = ZoneInfo(tenant.timezone)
    # Reserve room for reviews even when many newer open alerts dominate the feed.
    reviews = (await db.scalars(stmt.where(Alert.status == "disputed").limit(4))).all()
    if reviews:
        lines.append("\n<b>На проверке · без штрафа</b>")
        lines.extend(_review_item(alert, zone) for alert in reviews[:3])
        if len(reviews) > 3:
            lines.append("Остальные эпизоды на проверке — в кабинете.")

    condition = Alert.status != "disputed" if history else Alert.status.in_(("new", "acknowledged"))
    alerts = (await db.scalars(stmt.where(condition).limit(13))).all()
    if reviews and alerts:
        lines.append("\n<b>Другие замечания</b>" if history else "\n<b>Открытые замечания</b>")
    for alert in alerts[:12]:
        local = utc(alert.created_at).astimezone(zone)
        entry = [f"\n№{alert.id} · {local:%d.%m %H:%M} · {review_label(alert)}"]
        if desk_seconds(alert) is not None or dismissed_desk(alert):
            entry.append(safe(alert.zone_name or "Ресепшен", 45))
        else:
            entry.append(safe(alert.description or alert.type, 130))
        if detail := observation(alert, zone):
            entry.append(detail)
        lines.append("\n".join(entry))
    if len(alerts) > 12:
        lines.append("\nОстальные замечания — в кабинете.")
    if not alerts and not reviews:
        lines.append("Замечаний нет")
        if not has_checks(cameras_by_salon().get(tenant.id, []), now):
            lines.append(
                _closed_hours(tenant, now)
                or "Сейчас нет свежих проверок правил. Состояние камер и ИИ — /status."
            )
    return _message(lines)


async def _today(db: AsyncSession, tenant: Tenant, now: datetime) -> tuple[datetime, dict]:
    start = now.astimezone(ZoneInfo(tenant.timezone)).replace(hour=0, minute=0, second=0, microsecond=0)
    stats, _ = await aggregate(db, start, now, tenant.id)
    return start, stats.to_dict()


async def service_status(db: AsyncSession, tenant: Tenant, now: datetime, target_ids: list[int]) -> str:
    start, today = await _today(db, tenant, now)
    pending = today["pending_review"]
    counts = f"Сегодня · замечаний {today['total']} · на проверке без штрафа {pending} · /alerts"
    # Count cards created today that Telegram accepted, even during retries of an edit.
    accepted = await db.scalar(select(func.count(Job.id)).where(
        Job.tenant_id == tenant.id, Job.target_id.in_(target_ids), Job.alert_id.is_not(None),
        Job.created_at >= start, Job.created_at <= now, Job.message_id.is_not(None), Job.sent_at.is_not(None),
    ))
    counts += f"\nTelegram принял карточек для этого чата за сегодня — {accepted}. Обновления не считаются."
    return camera_status(tenant, now, counts=counts)


async def digest(db: AsyncSession, tenant: Tenant, now: datetime, narrative: bool = False) -> str:
    start, today = await _today(db, tenant, now)
    pending = today["pending_review"]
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
        f"На проверке · без штрафа · {pending}" + (" · /alerts" if pending else ""),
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
    return _message(lines)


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
    return _message(lines)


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
        targets = (await db.scalars(authorized_targets().where(Target.role != "support"))).all()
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
