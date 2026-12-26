"""Mobile incident notifications. Only static markup is trusted."""

from datetime import UTC, datetime
from html import escape
from zoneinfo import ZoneInfo

from sentinel.core.config import get_settings
from sentinel.db.models.person import Alert
from sentinel.db.models.tenant import Tenant

cfg = get_settings()
DESK_CODE = "RB-CH11-RECEPTION-EMPTY"
STATUS = {
    "new": "Новое",
    "acknowledged": "В работе",
    "resolved": "Устранено",
    "false_positive": "Ложное срабатывание",
    "disputed": "На проверке",
}
SEVERITY = {
    "critical": "🔴 Критично",
    "high": "🟠 Важно",
    "medium": "🟡 Внимание",
    "low": "🟢 Замечание",
}
ACTIONS = {"ack": "acknowledged", "fix": "resolved", "fp": "false_positive"}
LABELS = {"admin": "Смена", "manager": "Управляющий", "owner": "Владелец", "support": "Техподдержка"}


def safe(value: object, limit: int = 60) -> str:
    return escape(" ".join(str(value or "").split())[:limit], quote=False)


def utc(value: datetime) -> datetime:
    # SQL timestamps are UTC. SQLite test drivers can drop the timezone.
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def elapsed(alert: Alert) -> int:
    """Escalation clock since alert creation, independent of the desk timer."""
    if not alert.last_seen_at:
        return 0
    return max(0, int((utc(alert.last_seen_at) - utc(alert.created_at)).total_seconds()))


def duration(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    if not minutes:
        return f"{seconds} с"
    hours, minutes = divmod(minutes, 60)
    prefix = f"{hours} ч {minutes:02d}" if hours else str(minutes)
    return f"{prefix} мин {seconds:02d} с"


def desk_seconds(alert: Alert) -> int | None:
    # Legacy alerts only have a rounded duration in the original description.
    if (alert.remark_code == DESK_CODE and alert.absence_seconds is not None
            and alert.absence_seconds > 0 and alert.absence_started_at and alert.last_seen_at):
        return alert.absence_seconds
    return None


def dismissed_desk(alert: Alert) -> bool:
    return alert.remark_code == DESK_CODE and alert.status == "false_positive"


def review_label(alert: Alert) -> str:
    if alert.ended_at and alert.status == "new":
        return "Ожидает разбора"
    return STATUS.get(alert.status, "Проверка")


def observation(alert: Alert, zone: ZoneInfo) -> str:
    seconds = desk_seconds(alert)
    if seconds is not None and alert.absence_started_at and alert.last_seen_at:
        start, seen = utc(alert.absence_started_at), utc(alert.last_seen_at)
        first, last = start.astimezone(zone), seen.astimezone(zone)
        fmt = "%H:%M:%S" if first.date() == last.date() else "%d.%m %H:%M:%S"
        label = "Наблюдение ИИ" if dismissed_desk(alert) else "ИИ не видел сотрудника"
        lines = [f"<b>{label} · {duration(seconds)}</b>",
                 f"Отметки ИИ · {first.strftime(fmt)} — {last.strftime(fmt)}"]
        if int((seen - start).total_seconds()) > seconds:
            lines.append("Паузы не входят в отсчёт.")
        if alert.ended_at:
            end = utc(alert.ended_at).astimezone(zone)
            if last.replace(microsecond=0) == end.replace(microsecond=0):
                lines.append("Новых подтверждений нет.")
            else:
                lines.append(f"Наблюдение завершено в {end:%H:%M:%S}.")
        return "\n".join(lines)
    if alert.ended_at:
        end = utc(alert.ended_at).astimezone(zone)
        if alert.remark_code == DESK_CODE and alert.last_seen_at:
            last = utc(alert.last_seen_at).astimezone(zone)
            if last == end:
                return f"После {last:%H:%M:%S} новых подтверждений нет. Возвращение не зафиксировано."
            return (f"Последняя отметка ИИ в {last:%H:%M:%S}. Эпизод завершён в {end:%H:%M:%S}. "
                    "Время возвращения неизвестно.")
        return f"С {end:%H:%M} ИИ больше не подтверждает нарушение"
    if alert.status in ("new", "acknowledged") and elapsed(alert) >= 60:
        return f"После первого сообщения прошло {elapsed(alert) // 60} мин"
    return ""


def caption(alert: Alert, tenant: Tenant, camera: str, *, escalation_time: str | None = None) -> str:
    zone = ZoneInfo(tenant.timezone)
    local = utc(alert.created_at).astimezone(zone)
    measured = desk_seconds(alert) is not None
    dismissed = dismissed_desk(alert)
    lines = [
        f"<b>{SEVERITY.get(alert.severity, 'Замечание')} · №{alert.id}</b>",
        f"{safe(tenant.name, 55)} · {local:%d.%m %H:%M}",
        " · ".join(safe(part, 45) for part in (camera, alert.zone_name) if part),
    ]
    if measured:
        lines.append(observation(alert, zone))
    if alert.remark_code:
        lines.append(f"{safe(alert.chapter, 42)} · <code>{safe(alert.remark_code, 52)}</code>")
        if alert.source_ref:
            lines.append(safe(alert.source_ref, 55))
    if alert.title and not dismissed:
        lines.append(f"\n<b>{safe(alert.title, 65)}</b>")
    if not measured and not dismissed:
        lines.append(safe(alert.description or alert.type, 130))
    if not dismissed and isinstance(alert.vlm_verdict, dict):
        result = alert.vlm_verdict
        verdict = result.get("reason") or result.get("summary") or result.get("verdict")
        if verdict:
            lines.append(f"Проверка AI · {safe(verdict, 75)}")
    if alert.action and not dismissed:
        lines.append(f"\n<b>Что сделать</b>\n{safe(alert.action, 115)}")
    if not measured and (detail := observation(alert, zone)):
        lines.append(detail)
    if alert.escalated_level in (1, 2):
        role = LABELS["manager" if alert.escalated_level == 1 else "owner"]
        when = f" · {safe(escalation_time, 5)}" if escalation_time else ""
        lines.append(f"Эскалация · уровень {alert.escalated_level} · {role}{when}")
    actor = alert.resolved_by or alert.acknowledged_by
    status = review_label(alert)
    lines.append(f"<b>{status}</b>" + (f" · {safe(actor, 36)}" if actor else ""))
    return "\n".join(lines)


def controls(alert: Alert) -> dict:
    buttons = []
    if alert.status == "new":
        buttons.append({"text": "✅ В работе", "callback_data": f"rb:{alert.id}:ack"})
    rows = []
    if alert.status in {"new", "acknowledged"}:
        buttons.append({"text": "✔ Устранено", "callback_data": f"rb:{alert.id}:fix"})
        rows.append(buttons)
        rows.append([{"text": "❌ Ложное срабатывание", "callback_data": f"rb:{alert.id}:fp"}])
    if cfg.FRONTEND_URL.startswith("https://"):
        url = cfg.FRONTEND_URL.rstrip("/") + f"/?incident={alert.id}"
        rows.append([{"text": "🔗 Открыть в кабинете", "url": url}])
    return {"inline_keyboard": rows}
