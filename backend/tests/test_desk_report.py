"""Desk checks reported by Telegram are observations, not delivery receipts."""

from datetime import UTC, datetime, timedelta

import pytest

from sentinel.db.models.tenant import Tenant
from sentinel.services.notifications import reports

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
SALON = Tenant(id="test", name="Тестовый салон", timezone="Europe/Moscow")


def camera(state="counting", **overrides):
    stamp = (NOW - timedelta(seconds=22)).isoformat()
    return {
        "stream_status": "online", "last_frame_at": stamp, "running": True,
        "analysis_active": True, "analysis_status": "ready", "rules_active": True,
        "last_rule_check_at": stamp, "name": "Стойка <1>",
        "reception_timer": {"state": state, "observed_sec": 61, "threshold_sec": 180, "samples": 9},
        **overrides,
    }


def status(monkeypatch, *rows):
    monkeypatch.setattr(reports, "cameras_by_salon", lambda: {"test": rows})
    return reports.camera_status(SALON, NOW)


@pytest.mark.parametrize("state,expected", [
    ("occupied", "ИИ видит сотрудника, отсчёт не идёт"),
    ("uncertain", "Стойка может быть занята · отсутствие не засчитывается"),
    ("counting", "сотрудника не видно · 1 мин 01 с из 3 мин 00 с · проверок 9"),
    ("paused", "нет свежих проверок, отсчёт на паузе"),
])
def test_each_reason_without_extrapolation(monkeypatch, state, expected):
    reply = status(monkeypatch, camera(state))
    assert expected in reply and "1 мин 23 с" not in reply
    assert "Стойка &lt;1&gt;" in reply and "12:59:38" in reply
    assert "отправ" not in reply and "достав" not in reply


def test_threshold_does_not_imply_confirmation_or_notification(monkeypatch):
    cam = camera()
    cam["reception_timer"].update(observed_sec=185, samples=2)
    reply = status(monkeypatch, cam)
    assert "нужны новые проверки" in reply and "подтвердил" not in reply
    cam["reception_timer"].update(state="confirmed", samples=3)
    reply = status(monkeypatch, cam)
    assert "ИИ не видит сотрудника 3 мин 05 с · порог 3 мин 00 с · проверок 3" in reply
    assert "отправ" not in reply and "достав" not in reply


def test_desk_activity_is_for_service_recipients_only(monkeypatch):
    row = camera("paused", reception_activity={
        "window_minutes": 15, "occupied": 49, "uncertain": 13, "not_seen": 40, "pauses": 2,
    })
    reply = status(monkeypatch, row)
    assert "отсчёт на паузе" in reply and "15 мин · кадров 102" in reply
    assert "Сотрудник виден — 49, неясно — 13, не виден — 40" in reply
    assert "Пауз в проверках — 2" in reply
    assert "кадров 102" not in reports.camera_status(SALON, NOW, show_desk=False)


def test_stale_timer_and_absent_timer(monkeypatch):
    stale = camera(last_rule_check_at=(NOW - timedelta(seconds=31)).isoformat())
    reply = status(monkeypatch, stale, camera(reception_timer=None), camera(reception_timer={}))
    assert reply.count("Стойка ·") == 1 and "отсчёт на паузе" in reply
    assert "1 мин 01 с" not in reply


def test_single_failed_capture_does_not_imply_failed_analysis(monkeypatch):
    code = "OPEN000556 https://example.invalid/?token=PRIVATE"
    reply = status(monkeypatch, camera(last_error=code, retry_in_sec=3))
    assert "OPEN000556 · Hik-Connect не выдал новый снимок" in reply
    assert "Просмотр видео может работать" in reply and "PRIVATE" not in reply
    assert "ИИ работает · правила проверяются" in reply and "1 мин 01 с из 3 мин 00 с" in reply
    assert "приостановлен" not in reply and "повтор через 3 с" in reply
    reply = status(monkeypatch, camera(stream_status="timeout", last_error=code))
    assert "OPEN000556" in reply and "отсчёт на паузе" in reply
    assert "За сбой штрафов нет" in reply and "1 мин 01 с" not in reply


def test_long_salon_status_fits_telegram_message(monkeypatch):
    rows = [camera(name="Т" * 60, last_error="OPEN000556", hik_channel=i) for i in range(1, 21)]
    reply = status(monkeypatch, *rows)
    assert len(reply) <= 4096 and "Ещё 8 камер" in reply


@pytest.mark.parametrize("slots,closed,expected", [
    ([["10:00", "13:00"], ["14:00", "19:00"]], False, "10:00–13:00, 14:00–19:00"),
    ([["14:00", "22:00"]], False, "Вне рабочих часов"),
    ([], False, "Сегодня выходной"),
    ([["10:00", "22:00"]], True, "отмечен как закрытый"),
    ([["10:00", "22:00"]], False, "Проверьте часы работы"),
    (None, False, "Проверьте часы работы"),
])
def test_inactive_checks_explain_salon_hours(monkeypatch, slots, closed, expected):
    tenant = Tenant(
        id="test", name="Салон", timezone="Europe/Moscow", is_active=True, closed=closed,
        schedule={"0": slots} if slots is not None else None,
    )
    monkeypatch.setattr(reports, "cameras_by_salon", lambda: {"test": [camera(rules_active=False)]})
    reply = reports.camera_status(tenant, NOW)
    assert "13:00 по времени салона" in reply and expected in reply
    if expected != "Проверьте часы работы":
        assert "Проверьте часы работы" not in reply
        assert "нет свежих проверок" not in reply
