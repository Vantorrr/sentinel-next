"""Mobile incident notifications. Only static markup is trusted."""

from datetime import UTC, datetime
from html import escape
from zoneinfo import ZoneInfo

from sentinel.core.config import get_settings
from sentinel.db.models.person import Alert
from sentinel.db.models.tenant import Tenant

cfg = get_settings()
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
    if not alert.last_seen_at:
        return 0
    return max(0, int((utc(alert.last_seen_at) - utc(alert.created_at)).total_seconds()))


def caption(alert: Alert, tenant: Tenant, camera: str) -> str:
    local = utc(alert.created_at).astimezone(ZoneInfo(tenant.timezone))
    lines = [
        f"<b>{SEVERITY.get(alert.severity, 'Замечание')} · №{alert.id}</b>",
        f"{safe(tenant.name, 55)} · {local:%d.%m %H:%M}",
        " · ".join(safe(part, 45) for part in (camera, alert.zone_name) if part),
    ]
    if alert.remark_code:
        lines.append(f"{safe(alert.chapter, 42)} · <code>{safe(alert.remark_code, 52)}</code>")
        if alert.source_ref:
            lines.append(safe(alert.source_ref, 55))
    if alert.title:
        lines.append(f"\n<b>{safe(alert.title, 65)}</b>")
    lines.append(safe(alert.description or alert.type, 155))
    if isinstance(alert.vlm_verdict, dict):
        result = alert.vlm_verdict
        verdict = result.get("reason") or result.get("summary") or result.get("verdict")
        if verdict:
            lines.append(f"Проверка AI · {safe(verdict, 75)}")
    if alert.action:
        lines.append(f"\n<b>Что сделать</b>\n{safe(alert.action, 115)}")
    if alert.ended_at:
        lines.append("Событие завершилось")
    elif alert.status in ("new", "acknowledged") and elapsed(alert) >= 60:
        lines.append(f"Нарушение продолжается {elapsed(alert) // 60} мин")
    actor = alert.resolved_by or alert.acknowledged_by
    status = STATUS.get(alert.status, "Проверка")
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
