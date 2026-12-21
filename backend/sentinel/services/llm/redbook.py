"""
Красная книга Вай Тай — operational knowledge + turnkey compliance remarks.

Deterministic rules (zone timers) = exact. LLM narrative = style layer.
We do NOT claim pose/uniform CV at 100% — those need extra models later.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

Severity = Literal["critical", "high", "medium", "low"]

REDBOOK_CAMERA_RULES = """
Красная книга Вай Тай, редакция 2019. Опирайся на факты, а не догадки.
Глава 3, §3.1 п.2–7 (с. 11): любого входящего встречают стоя с жестом «вай»,
предлагают присесть и напиток. Ожидание у входа — сигнал для проверки.
Глава 17, §17.3 п.2 (с. 52): за стойкой нужен присмотр, на время отсутствия
администратора его вправе заменить мастер. Код CH11 сохранён для совместимости.
Между встречами сидеть за стойкой прямо не запрещено. Присутствие сотрудника
с телефоном не означает, что стойка пустая.
Администратор (§ 1.2, пп. 5–7, с. 6) носит бейдж, колготки телесного цвета
и балетки или лодочки белого, телесного, чёрного или фиолетового цвета.
По камере нельзя надёжно определить отсутствие телесных колготок.
Мастер (чек-лист №3, пп. 4 и 20, с. 46) может быть босиком при аккуратном
педикюре. Мастеру запрещено пользоваться мобильным телефоном.
Администратор ведёт рабочие звонки и переписку (§ 1.1, п. 8, с. 5 и с. 36).
Личные вещи, включая гаджеты, нельзя оставлять на виду (§ 17.3, п. 3, с. 52).
Назначение устройства по кадру неизвестно. Не переноси запрет мастера на администратора.
Глава 6 (с. 18), чек-лист №2 (с. 45): чай после процедуры, при других гостях
допустима небольшая задержка. Нельзя определить завершение процедуры по одному фото.
Пороги в секундах и штрафы — настройки пилота. Не приписывай их книге.
Без телеметрии и при сбое камеры нельзя оценивать смену. Не выдумывай позы, жесты,
слова и состояние гостей. Оспоренные замечания требуют проверки.
"""

REDBOOK_CHAT_KNOWLEDGE = """
Ты — Sentinel для сети Вай Тай. Судишь сервис по Красной книге Вай Тай.
Отвечай кратко, по делу. Если стандарт нарушен — называй главу и замечание.
Различай отсутствие замечаний и отсутствие данных.
"""

REDBOOK_SUMMARY_PROMPT = f"""Ты — Sentinel, доверенный помощник владельца сети «Вай Тай».
Докладывай по стандартам Красной книги.

{REDBOOK_CAMERA_RULES}

Правила:
- 2–4 предложения, живой русский.
- Нарушение = ALERT с главой Красной книги.
- Спокойно и по стандарту — скажи прямо.

Отвечай строго JSON без markdown:
{{
  "narrative": "...",
  "occupancy": <int>,
  "mood": "позитивное|нейтральное|напряжённое",
  "alerts": ["..."],
  "insights": ["..."]
}}"""


@dataclass(frozen=True)
class RedBookRemark:
    code: str
    chapter: str
    title: str
    severity: Severity
    description: str
    action: str
    telegram_emoji: str

    def to_payload(self, **extra: Any) -> dict[str, Any]:
        return {
            "redbook": True,
            "remark_code": self.code,
            "chapter": self.chapter,
            "title": self.title,
            "severity": self.severity,
            "description": self.description,
            "action": self.action,
            "telegram_emoji": self.telegram_emoji,
            **extra,
        }


def remark_guest_unattended(*, zone_name: str, wait_min: float) -> RedBookRemark:
    return RedBookRemark(
        code="RB-CH3-UNATTENDED",
        chapter="Глава 3 — Встреча Гостя",
        title="Гость без встречи",
        severity="critical",
        description=(
            f"Замечание: Гость ждёт в «{zone_name}» уже {wait_min} мин без внимания. "
            f"По Красной книге Администратор обязан встать и выйти навстречу с жестом «вай»."
        ),
        action="Немедленно встретить Гостя стоя у входа/ресепшен. Предложить чай/воду.",
        telegram_emoji="🔴",
    )


def remark_staff_absent(*, zone_name: str, absence_min: float) -> RedBookRemark:
    return RedBookRemark(
        code="RB-CH11-RECEPTION-EMPTY",
        chapter="Глава 17.3, п. 2 — Присмотр за стойкой",
        title="Ресепшен без Администратора",
        severity="high",
        description=(
            f"Замечание: зона «{zone_name}» без персонала {absence_min} мин. "
            f"За стойкой может остаться мастер. Проверьте подмену."
        ),
        action="Обеспечьте присутствие администратора или мастера у стойки.",
        telegram_emoji="🟠",
    )


def format_telegram_remark(
    remark: RedBookRemark,
    *,
    tenant_name: str = "",
    camera_id: str = "",
    time_str: str = "",
) -> str:
    lines = [
        f"{remark.telegram_emoji} <b>ЗАМЕЧАНИЕ · Красная книга</b>",
    ]
    if tenant_name:
        lines.append(f"Салон: <b>{tenant_name}</b>")
    lines.extend([
        f"<b>{remark.title}</b>",
        f"{remark.chapter}",
        "",
        remark.description,
        "",
        f"✅ Что сделать: {remark.action}",
    ])
    meta = []
    if camera_id and camera_id != "__system__":
        meta.append(f"📷 {camera_id}")
    if time_str:
        meta.append(time_str)
    if meta:
        lines.append("")
        lines.append(" · ".join(meta))
    lines.append(f"\n<code>{remark.code}</code>")
    return "\n".join(lines)


def redbook_system_for_chat() -> str:
    return (
        REDBOOK_CHAT_KNOWLEDGE
        + "\n\n"
        + REDBOOK_CAMERA_RULES
        + "\n\nЕсли нужны данные — вызывай инструменты. Время указывай явно."
    )


# Turnkey zone presets for a typical reception camera (1920x1080 reference).
# User can adjust polygons in UI after apply.
REDBOOK_ZONE_PRESETS: list[dict[str, Any]] = [
    {
        "name": "Вход (Красная книга)",
        "zone_type": "entrance",
        "staff_required": False,
        "max_absence_seconds": 300,
        "max_wait_seconds": 45,
        "polygon": [[40, 200], [700, 200], [700, 1000], [40, 1000]],
        "hint": "Зона двери/входа — Гость должен быть встречен ≤45 сек",
    },
    {
        "name": "Ресепшен (Красная книга)",
        "zone_type": "reception",
        "staff_required": True,
        "max_absence_seconds": 180,
        "max_wait_seconds": 60,
        "polygon": [[720, 180], [1500, 180], [1500, 900], [720, 900]],
        "hint": "Стойка Администратора — staff required, пусто ≤3 мин",
    },
    {
        "name": "Ожидание / чай (Красная книга)",
        "zone_type": "waiting",
        "staff_required": False,
        "max_absence_seconds": 300,
        "max_wait_seconds": 90,
        "polygon": [[1100, 400], [1850, 400], [1850, 1050], [1100, 1050]],
        "hint": "Кресла ожидания — после процедуры чай и внимание",
    },
]

RECEPTION_ZONE_DEFAULTS = {
    "zone_type": "reception",
    "staff_required": True,
    "max_absence_seconds": 180,
    "max_wait_seconds": 60,
}

ENTRANCE_ZONE_DEFAULTS = {
    "zone_type": "entrance",
    "staff_required": False,
    "max_absence_seconds": 300,
    "max_wait_seconds": 45,
}


def scale_preset_polygon(
    polygon: list[list[int]],
    width: int = 1920,
    height: int = 1080,
) -> list[list[int]]:
    """Scale preset from 1920x1080 reference to camera frame size."""
    if width <= 0 or height <= 0:
        return polygon
    sx, sy = width / 1920.0, height / 1080.0
    return [[int(x * sx), int(y * sy)] for x, y in polygon]
