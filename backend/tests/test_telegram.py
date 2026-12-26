"""No Telegram calls leave the process. DB tests run in a disposable, rolled-back schema."""

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from sentinel.api.routes.notifications import _delivery, router
from sentinel.core.auth import TenantContext, get_current_tenant
from sentinel.core.events import EventBus
from sentinel.db.base import Base, get_db
from sentinel.db.models.notifications import NotificationLog as Job
from sentinel.db.models.notifications import NotificationTarget as Target
from sentinel.db.models.person import Alert
from sentinel.db.models.tenant import Tenant, default_schedule
from sentinel.services.analytics.evidence import attach_photo
from sentinel.services.notifications import cards, commands, outbox, reports, telegram
from sentinel.services.notifications.client import TelegramAPI, TelegramError

NOW = datetime(2026, 12, 21, 9, 15, tzinfo=UTC)
JPEG = b"\xff\xd8\xffmock\xff\xd9"
DB_URL = os.getenv("EDGE_TEST_DATABASE_URL")
BASE = "/notifications"


def incident(tenant="a", now=NOW, age=0):
    return Alert(
        tenant_id=tenant, camera_id="camera", location_id="reception", severity="critical",
        type="client.unattended", remark_code="RB-CH3-UNATTENDED", chapter="Глава 3", source_ref="§ 3.1, с. 11",
        description="Гость ждёт <5 мин", title="Встреча", zone_name="Зона 1",
        action="Встретить гостя", status="new", last_seen_at=now,
        created_at=now - timedelta(seconds=age), vlm_verdict={"reason": "Нет сотрудника"},
    )


@pytest.mark.parametrize("duration,level", [(0, 0), (239, 0), (240, 1), (899, 1), (900, 2)])
def test_escalate_only_fresh_observations(duration, level):
    row = incident(age=duration)
    assert outbox.level_due(row, NOW) == level
    assert outbox.level_due(row, NOW + timedelta(seconds=31)) is None
    row.ended_at = NOW
    assert outbox.level_due(row, NOW) is None
    row.ended_at = None
    for status in ("acknowledged", "resolved", "disputed", "false_positive"):
        row.status = status
        assert outbox.level_due(row, NOW) is None


def test_card_caption_and_actions(monkeypatch):
    monkeypatch.setattr(telegram.cfg, "FRONTEND_URL", "https://example.test")
    row = incident(age=300)
    row.id = 42
    tenant = Tenant(name="Имя <b>", timezone="Europe/Moscow")
    caption = cards.caption(row, tenant, "Камера & вход")
    assert "&lt;b&gt;" in caption and "Камера &amp; вход" in caption and "&lt;5" in caption
    assert "§ 3.1, с. 11" in caption
    assert "12:10" in caption and "После первого сообщения прошло 5 мин" in caption
    assert "Нет сотрудника" in caption
    assert "Встретить гостя" in caption and "RB-CH3-UNATTENDED" in caption
    rows = cards.controls(row)["inline_keyboard"]
    assert rows[-1][0]["url"] == "https://example.test/?incident=42"
    assert row.id and {b["callback_data"] for r in rows[:-1] for b in r} == {
        "rb:42:ack", "rb:42:fix", "rb:42:fp",
    }
    row.ended_at = NOW
    ended = cards.caption(row, tenant, "Камера")
    assert "С 12:15 ИИ больше не подтверждает нарушение" in ended
    assert "Ожидает разбора" in ended and "Новое" not in ended and "прошло" not in ended
    row.status = "resolved"
    assert "Устранено" in cards.caption(row, tenant, "Камера")
    assert cards.controls(row)["inline_keyboard"] == rows[-1:]


def test_desk_card_does_not_infer_when_someone_returned():
    row = incident(age=180)
    row.remark_code = "RB-CH11-RECEPTION-EMPTY"
    tenant = Tenant(name="Тест", timezone="Europe/Moscow")
    row.ended_at = NOW
    expired = cards.caption(row, tenant, "Стойка")
    assert "После 12:15:00 новых подтверждений нет" in expired
    assert expired.count("12:15:00") == 1
    row.ended_at = NOW + timedelta(seconds=10)
    ended = cards.caption(row, tenant, "Стойка")
    assert "Последняя отметка ИИ в 12:15:00" in ended
    assert "Эпизод завершён в 12:15:10. Время возвращения неизвестно" in ended


def test_desk_caption_uses_observations_across_gaps_and_midnight():
    tenant = Tenant(name="Тест", timezone="Europe/Moscow")
    row = incident(now=NOW.replace(hour=21), age=80)
    row.remark_code = "RB-CH11-RECEPTION-EMPTY"
    row.title = "Ресепшен без присмотра"
    row.description = "Сотрудника нет 3 мин"
    row.action = "Проверьте стойку"
    row.absence_started_at = row.last_seen_at - timedelta(seconds=3744)
    row.absence_seconds = 3727
    row.ended_at = row.last_seen_at
    caption = cards.caption(row, tenant, "Вход")
    assert "ИИ не видел сотрудника · 1 ч 02 мин 07 с" in caption
    assert "21.12 23:12:36 — 22.12 00:15:00" in caption and caption.count("00:15:00") == 1
    assert "Паузы не входят" in caption and "Новых подтверждений нет" in caption
    assert "Проверьте стойку" in caption and row.description not in caption
    assert outbox.level_due(row, row.last_seen_at) is None
    row.status = "false_positive"
    rejected = cards.caption(row, tenant, "Вход")
    assert "Ложное срабатывание" in rejected and "Наблюдение ИИ" in rejected
    assert not any(part in rejected for part in (row.title, row.description, row.action, "сотрудника"))


def test_daily_windows_exclude_breaks():
    tenant = Tenant(is_active=True, timezone="Europe/Moscow", schedule=default_schedule())
    tenant.schedule["0"] = [["10:00", "12:30"], ["13:30", "22:00"]]
    due = lambda hr, m: reports.report_due(tenant, NOW.replace(hour=hr, minute=m))
    assert due(7, 0) == "morning" and due(18, 59) == "evening"
    assert due(9, 29) is None and due(10, 30) is None and due(19, 0) is None
    tenant.closed = True
    assert due(7, 0) is None


async def test_multipart_and_rate_limits_do_not_leak_token():
    def handler(req):
        if req.url.path.endswith("sendPhoto"):
            assert b'filename="incident.jpg"' in req.content and JPEG in req.content
            assert b'"inline_keyboard"' in req.content
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        return httpx.Response(429, json={"parameters": {"retry_after": 33}, "description": "SECRET"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        api = TelegramAPI(http, "SECRET")
        result = await api.call("sendPhoto", photo=JPEG, reply_markup={"inline_keyboard": []})
        assert result["message_id"] == 1
        with pytest.raises(TelegramError) as caught:
            await api.call("sendMessage")
        job = Job(attempts=1, status="pending")
        outbox.retry(job, caught.value, NOW)
        assert job.next_attempt_at == NOW + timedelta(seconds=33) and "SECRET" not in job.last_error
        outbox.retry(job, TelegramError(502), NOW)
        assert job.next_attempt_at == NOW + timedelta(seconds=2)
        outbox.retry(job, TelegramError(403), NOW)
        assert job.status == "failed"


async def test_group_admin_and_private_identity():
    api = TelegramAPI(None, "test")
    api.call = AsyncMock(side_effect=[{"status": "member"}, {"status": "administrator"}, TelegramError(403)])
    group = {"id": -1, "type": "supergroup"}
    user = {"id": 5}
    assert not await api.may_manage(group, user)
    assert await api.may_manage(group, user)
    assert not await api.may_manage(group, user)
    assert not await api.may_manage({"id": 4, "type": "private"}, user)
    assert await api.may_manage({"id": 5, "type": "private"}, user)


@pytest.mark.parametrize("cmd,linked", [("/start", None), ("/help", 42)])
async def test_personal_key_is_entered_only_in_dashboard(monkeypatch, cmd, linked):
    session = AsyncMock()
    session.__aenter__.return_value.scalar.return_value = linked
    monkeypatch.setattr(commands, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(telegram.cfg, "FRONTEND_URL", "https://example.test/")
    api = TelegramAPI(None, "test")
    api.call = AsyncMock()
    msg = {"chat": {"id": 5, "type": "private"}, "from": {"id": 5}, "text": cmd}
    await commands.message(api, msg, "DemoBot")
    sent = api.call.await_args.kwargs
    assert "Подключить Telegram" in sent["text"] and "Не отправляйте" in sent["text"]
    assert sent["reply_markup"] == {"inline_keyboard": [[{
        "text": "Войти по личному ключу", "url": "https://example.test/?key",
    }]]}
    if linked:
        assert "/alerts" in sent["text"]
        assert "обновляет одну карточку" in sent["text"]
    monkeypatch.setattr(telegram.cfg, "FRONTEND_URL", "http://example.test/")
    await commands.message(api, msg, "DemoBot")
    assert "inline_keyboard" not in api.call.await_args.kwargs["reply_markup"]


async def test_webhook_secret_and_duplicate_updates(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    bot = telegram.TelegramNotifier()
    bot.api = AsyncMock()
    monkeypatch.setattr(telegram, "current", bot)
    redis = AsyncMock()
    redis.set.side_effect = [True, True, None]
    monkeypatch.setattr(EventBus.get(), "_pub", redis)
    handler = AsyncMock()
    monkeypatch.setattr(commands, "message", handler)
    monkeypatch.setattr(telegram.cfg, "TELEGRAM_WEBHOOK_URL", "https://example.test")
    monkeypatch.setattr(telegram.cfg, "TELEGRAM_WEBHOOK_SECRET", "x" * 32)
    path = BASE + "/telegram/webhook"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.post(path)).status_code == 403
        for _ in range(2):
            r = await c.post(path, headers={"X-Telegram-Bot-Api-Secret-Token": "x" * 32},
                             json={"update_id": 42, "message": {}})
            assert r.status_code == 200
        handler.assert_awaited_once()


@pytest.fixture
async def tg(monkeypatch, tmp_path):
    if not DB_URL:
        pytest.skip("Set EDGE_TEST_DATABASE_URL to disposable Postgres")
    engine = create_async_engine(DB_URL)
    async with engine.connect() as conn:
        transaction = await conn.begin()
        schema = "test_tg_" + uuid4().hex
        await conn.execute(text(f"CREATE SCHEMA {schema}"))
        await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
        await conn.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
        for module in (telegram, outbox, commands, reports):
            monkeypatch.setattr(module, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(telegram.cfg, "TELEGRAM_BOT_TOKEN", "test")
        monkeypatch.setattr(telegram.cfg, "EVIDENCE_DIR", tmp_path)
        now = datetime.now(UTC)
        async with sessions.begin() as db:
            for name in ("a", "b"):
                db.add(Tenant(id=name, name=f"Салон {name}", slug=name, schedule={
                    str(day): [["00:00", "24:00"]] for day in range(7)
                }))
            await db.flush()
            db.add_all([
                Target(tenant_id=scope, chat_id=str(i), role=role, label=role)
                for i, (scope, role) in enumerate((
                    ("a", "admin"), ("a", "manager"), ("a", "owner"), ("b", "owner"),
                    (None, "owner"), ("a", "support"), ("b", "support"),
                ), 1)
            ])
            row = incident(now=now)
            db.add(row)
            await db.flush()
            await attach_photo(row, JPEG)
        api = TelegramAPI(None, "test")
        api.call = AsyncMock(return_value={"message_id": 99})
        ctx = TenantContext("a", "admin")

        async def db_dep():
            async with sessions() as session:
                yield session

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_tenant] = lambda: ctx
        app.dependency_overrides[get_db] = db_dep
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                yield SimpleNamespace(api=api, sessions=sessions, alert_id=row.id, now=now, ctx=ctx, c=client)
        finally:
            await transaction.rollback()
    await engine.dispose()


async def test_send_escalate_authorize_and_edit(tg):
    async def observe(age):
        async with tg.sessions.begin() as db:
            row = await db.get(Alert, tg.alert_id)
            row.created_at = tg.now - timedelta(seconds=age)
            await outbox.queue_incident(db, row)
        while await outbox.deliver_one(tg.api):
            pass

    await observe(0)
    await observe(10)
    calls = tg.api.call.await_args_list
    assert len(calls) == 1 and calls[0].args[0] == "sendPhoto" and calls[0].kwargs["photo"] == JPEG
    assert calls[0].kwargs["protect_content"] is True
    await observe(240)
    await observe(900)
    sent = [call.kwargs["chat_id"] for call in calls if call.args[0] == "sendPhoto"]
    assert sorted(sent) == ["1", "2", "3", "5"]  # not the second salon's owner or support
    assert any(call.args[0] == "editMessageCaption" for call in calls)
    for chat, count in (("1", 1), ("2", 1), ("4", 0)):
        reply, = await commands._report(chat, "/status")
        assert f"для этого чата за сегодня — {count}" in reply
    support, = await commands._report("6", "/status")
    assert "для этого чата" not in support

    async def click(chat, message_id, action):
        await commands.callback(tg.api, {
            "id": "test", "data": f"rb:{tg.alert_id}:{action}", "from": {"id": chat},
            "message": {"chat": {"id": chat, "type": "private"}, "message_id": message_id},
        })
        async with tg.sessions() as db:
            return await db.get(Alert, tg.alert_id)

    assert (await click(4, 99, "fix")).status == "new"
    assert (await click(3, 98, "fix")).status == "new"
    ack = await click(3, 99, "ack")
    assert ack.acknowledged_by == "tg:3" and ack.acknowledged_at and ack.escalated_level == 2
    final = await click(3, 99, "fp")
    assert final.resolved_by == "tg:3" and final.status == "false_positive"
    await outbox.deliver_one(tg.api)
    last = tg.api.call.await_args
    assert last.args[0] == "editMessageCaption" and "Ложное срабатывание" in last.kwargs["caption"]


async def test_desk_card_edits_only_on_observed_minute_then_final_frame(tg, monkeypatch):
    start = tg.now.replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
    clock = SimpleNamespace(now=lambda tz: start)
    monkeypatch.setattr(outbox, "datetime", clock)
    monkeypatch.setattr(reports, "datetime", clock)

    async def observe(age, seconds, *, ended=False):
        observed = start + timedelta(seconds=age)
        clock.now = lambda tz: observed
        async with tg.sessions.begin() as db:
            row = await db.get(Alert, tg.alert_id)
            row.remark_code = "RB-CH11-RECEPTION-EMPTY"
            row.description = "ИИ не увидел сотрудника за 3 мин."
            row.created_at = start
            row.absence_started_at = start - timedelta(seconds=180)
            row.absence_seconds = seconds
            row.last_seen_at = observed
            # The first three minutes must not advance escalation.
            assert outbox.level_due(row, observed) == 0
            if ended:
                row.ended_at = observed + timedelta(seconds=9)
            await outbox.queue_incident(db, row)
        while await outbox.deliver_one(tg.api):
            pass

    await observe(0, 180)
    await observe(60, 235)  # five-second interruption, same observed minute
    tg.api.call.assert_awaited_once()
    initial = tg.api.call.await_args.kwargs["caption"]
    assert "ИИ не видел сотрудника · 3 мин 00 с" in initial
    assert "После первого сообщения" not in initial
    await observe(72, 247)
    assert "4 мин 07 с" in tg.api.call.await_args.kwargs["caption"]
    await observe(84, 259)
    await observe(96, 271, ended=True)
    calls = tg.api.call.await_args_list
    assert [c.args[0] for c in calls] == ["sendPhoto", "editMessageCaption", "editMessageCaption"]
    assert all(c.kwargs["message_id"] == 99 for c in calls[1:])
    final = calls[-1].kwargs["caption"]
    assert "4 мин 31 с" in final and "Наблюдение завершено" in final
    async with tg.sessions() as db:
        delivery = _delivery(await db.scalar(select(Job).where(Job.alert_id == tg.alert_id)))
        assert delivery["first_sent_at"] == start
        assert delivery["sent_at"] == start + timedelta(seconds=96)
        assert delivery["has_photo"] and "message_id" not in delivery
        tenant = await db.get(Tenant, "a")
        for history in (False, True):
            report = await reports.incidents(db, tenant, history)
            assert "4 мин 31 с" in report and "за 3 мин" not in report


async def test_multiple_roles_share_one_card_with_local_escalation_time(tg, monkeypatch):
    async with tg.sessions.begin() as db:
        for target_id in (2, 3, 5):
            (await db.get(Target, target_id)).chat_id = "1"
        (await db.get(Tenant, "a")).timezone = "Europe/Moscow"

    start = tg.now.replace(hour=9, minute=0) + timedelta(days=1)
    clock = SimpleNamespace(now=lambda tz: start)
    monkeypatch.setattr(outbox, "datetime", clock)
    monkeypatch.setattr(reports, "datetime", clock)

    async def observe(minutes, ended=False):
        now = start + timedelta(minutes=minutes)
        clock.now = lambda tz: now
        async with tg.sessions.begin() as db:
            row = await db.get(Alert, tg.alert_id)
            row.created_at = start
            if not ended:
                row.last_seen_at = now
            elif not row.ended_at:
                row.ended_at = now
            await outbox.queue_incident(db, row)
        while await outbox.deliver_one(tg.api):
            pass
        return tg.api.call.await_args.kwargs["caption"]

    assert "Эскалация" not in await observe(0)
    manager = await observe(4)
    assert "Эскалация · уровень 1 · Управляющий · 12:04" in manager
    assert "После первого сообщения прошло 4 мин" in manager
    owner = await observe(15)
    assert "Эскалация · уровень 2 · Владелец · 12:15" in owner
    ended = await observe(16, ended=True)
    assert "Эскалация · уровень 2 · Владелец · 12:15" in ended
    await observe(17, ended=True)
    calls = tg.api.call.await_args_list
    assert [c.args[0] for c in calls] == ["sendPhoto"] + ["editMessageCaption"] * 3
    assert all(c.kwargs["message_id"] == 99 for c in calls[1:])
    async with tg.sessions() as db:
        tenant = await db.get(Tenant, "a")
        assert len((await db.scalars(select(Job))).all()) == 1
        for history in (False, True):
            report = await reports.incidents(db, tenant, history)
            assert "Ожидает разбора" in report and "Новое" not in report
            assert "С 12:16 ИИ больше не подтверждает нарушение" in report
    assert "С 12:16 ИИ больше не подтверждает нарушение" in ended


async def test_support_quiet_hours_and_retry(tg, monkeypatch):
    monkeypatch.setattr(EventBus.get(), "_pub", None)
    async with tg.sessions.begin() as db:
        row = await db.get(Alert, tg.alert_id)
        await outbox.queue_incident(db, row)
        tenant = await db.get(Tenant, "a")
        tenant.closed = True
    assert await outbox.deliver_one(tg.api)
    tg.api.call.assert_not_awaited()
    await outbox.camera_health("a", "camera", "timeout", "OPEN000555")
    await outbox.camera_health("a", "camera", "timeout", "OPEN000555")
    tg.api.call.side_effect = TelegramError(429, 120)
    assert await outbox.deliver_one(tg.api)
    assert not await outbox.deliver_one(tg.api)
    call = tg.api.call.await_args
    assert call.kwargs["chat_id"] == "6" and "OPEN000555" in call.kwargs["text"]
    async with tg.sessions() as db:
        job = await db.scalar(select(Job).where(Job.kind == "support"))
        assert job.attempts == 1 and job.next_attempt_at >= tg.now + timedelta(seconds=119)


async def test_scoped_invites_and_owners(tg, monkeypatch):
    redis = AsyncMock()
    monkeypatch.setattr(EventBus.get(), "_pub", redis)
    monkeypatch.setattr(telegram, "current", SimpleNamespace(username="DemoBot"))
    result = await tg.c.get(BASE + "/targets")
    assert result.status_code == 200 and {row["tenant_id"] for row in result.json()["targets"]} == {"a"}
    assert (await tg.c.get(BASE + "/targets?tenant_id=b")).status_code == 403
    assert (await tg.c.delete(BASE + "/targets/4")).status_code == 404
    body = {"role": "owner", "network": True}
    assert (await tg.c.post(BASE + "/invites", json=body)).status_code == 403
    assert (await tg.c.post(BASE + "/invites?tenant_id=b", json={"role": "owner"})).status_code == 403
    response = await tg.c.post(BASE + "/invites", json={"role": "owner"})
    assert response.status_code == 200
    token = response.json()["url"].split("?start=")[1]
    redis.getdel.side_effect = [redis.set.await_args.args[1], None]
    for uid in (12, 13):
        await commands.message(tg.api, {
            "chat": {"id": uid, "type": "private"}, "from": {"id": uid},
            "text": f"/start@DemoBot {token}",
        }, "DemoBot")
    own = await commands._report("12", "/summary")
    assert len(own) == 1 and "Салон a" in own[0] and "Салон b" not in own[0]
    assert not await commands._report("13", "/summary")
    tg.ctx.role = "viewer"
    assert (await tg.c.get(BASE + "/logs")).status_code == 403
    tg.ctx.role = "superadmin"
    assert (await tg.c.post(BASE + "/invites", json=body)).status_code == 200
    network = await commands._report("5", "/summary")
    assert "Салон a" in network[0] and "Салон b" in network[0]


async def test_daily_digest_routed_once_per_salon(tg):
    evening = NOW.replace(hour=20, minute=58)
    async with tg.sessions.begin() as db:
        row = await db.get(Alert, tg.alert_id)
        row.created_at = evening - timedelta(minutes=5)
        row.status = "disputed"
    for _ in range(2):
        await reports.plan_reports(evening)
    async with tg.sessions() as db:
        rows = (await db.scalars(select(Job).where(Job.kind == "evening"))).all()
        assert len(rows) == 3
        for row in rows:
            assert f"Салон {row.tenant_id}" in row.body
            assert not ("Салон a" in row.body and "Салон b" in row.body)
            assert row.target_id in (2, 3, 4)
            count = 1 if row.tenant_id == "a" else 0
            assert f"На проверке · без штрафа · {count}" in row.body


async def test_reports_distinguish_zero_penalties_from_no_data(tg, monkeypatch):
    cameras = {"a": [{"stream_status": "offline"}], "b": [{"stream_status": "offline"}]}
    monkeypatch.setattr(reports, "cameras_by_salon", lambda: cameras)
    async with tg.sessions() as db:
        b = await db.get(Tenant, "b")
        summary = await reports.digest(db, b, tg.now)
        assert "Нет данных" in summary and "100/100" not in summary
        ranking = await reports.ranking(db, tg.now)
        assert "Салон b · нет данных" in ranking
        cameras["b"].append({
            "stream_status": "online", "analysis_status": "ready", "last_frame_at": tg.now.isoformat(),
        })
        assert "100/100" not in await reports.digest(db, b, tg.now)
        cameras["b"][-1]["last_rule_check_at"] = tg.now.isoformat()
        summary = await reports.digest(db, b, tg.now)
        assert "100/100" in summary and "1 из 2 камер" in summary
        assert "Салон b · 100" in await reports.ranking(db, tg.now)


async def test_pollers_share_one_transaction_lock(monkeypatch):
    if not DB_URL:
        pytest.skip("Set EDGE_TEST_DATABASE_URL to disposable Postgres")
    engine = create_async_engine(DB_URL)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(telegram, "AsyncSessionLocal", sessions)
    redis = AsyncMock()
    redis.get.return_value = "100"
    monkeypatch.setattr(EventBus.get(), "_pub", redis)
    bot = telegram.TelegramNotifier()
    bot.bot_id = 8_100_000_123
    bot.api = AsyncMock()
    bot.api.call.return_value = []
    try:
        async with sessions.begin() as holder:
            assert await holder.scalar(text(
                "SELECT pg_try_advisory_xact_lock(:bot_id)"
            ), {"bot_id": -bot.bot_id})
            await bot._poll_once()
            bot.api.call.assert_not_awaited()
        await bot._poll_once()
        assert bot.api.call.await_args.args[0] == "getUpdates"
        assert bot.api.call.await_args.kwargs["offset"] == 100
    finally:
        await engine.dispose()


async def test_personal_key_removal_revokes_chat_and_unused_grant(tg, monkeypatch):
    from sentinel.db.models.tenant import User
    redis = AsyncMock()
    monkeypatch.setattr(EventBus.get(), "_pub", redis)
    monkeypatch.setattr(telegram, "current", SimpleNamespace(username="DemoBot"))
    tg.ctx.user_id = "personal"
    tg.ctx.telegram_role = "owner"
    async with tg.sessions.begin() as db:
        db.add(User(id="personal", tenant_id="a", name="Test", role="admin",
                    email="key@example.invalid", password_hash="disabled",
                    access_key_hash="a" * 64, telegram_role="owner"))
    assert (await tg.c.post(BASE + "/invites", json={"role": "manager"})).status_code == 403
    assert (await tg.c.get(BASE + "/targets")).json()["targets"] == []
    assert (await tg.c.get(BASE + "/logs")).status_code == 200
    assert (await tg.c.delete(BASE + "/targets/3")).status_code == 404
    issued = []
    for _ in range(2):
        response = await tg.c.post(BASE + "/invites", json={"role": "owner"})
        assert response.status_code == 200
        issued.append(response.json()["url"].split("?start=")[1])
    redis.getdel.return_value = redis.set.await_args.args[1]
    for uid, token in enumerate(issued, start=71):
        await commands.message(tg.api, {
            "chat": {"id": uid, "type": "private"}, "from": {"id": uid},
            "text": f"/start {token}",
        }, "DemoBot")
        if uid == 71:
            assert await commands._report("71", "/summary")
            async with tg.sessions.begin() as db:
                db.add(Target(tenant_id="a", chat_id="71", role="support", user_id="personal", label="Tech"))
            own = (await tg.c.get(BASE + "/targets")).json()["targets"]
            assert {t["role"] for t in own} == {"owner", "support"}
            assert all(t["chat_id"] == "71" for t in own)
            assert (await tg.c.post(BASE + "/invites", json={"role": "support"})).status_code == 403
            async with tg.sessions.begin() as db:
                await db.delete(await db.get(User, "personal"))
    assert not await commands._report("71", "/summary")
    assert not await commands._report("72", "/summary")
    assert await commands._report("3", "/summary")  # Independent owner unaffected.


async def test_bot_responds_when_recorder_does_not_send_pictures(monkeypatch):
    tenant = Tenant(id="a", name="Салон", timezone="Europe/Moscow")
    cameras = [{
        "name": f"Вход {n}", "hik_channel": n, "stream_status": "timeout",
        "analysis_status": "ready", "last_error": "OPEN000555 https://private.test/?token=secret",
        "retry_in_sec": 12 + n, "last_frame_at": None,
    } for n in range(5, 9)]
    monkeypatch.setattr(reports, "cameras_by_salon", lambda: {"a": cameras})
    stats = SimpleNamespace(to_dict=lambda: {
        "total": 0, "critical": 0, "avg_response_seconds": None, "score": 100, "chapters": {},
        "pending_review": 0,
    })
    monkeypatch.setattr(reports, "aggregate", AsyncMock(return_value=(stats, {})))
    db = AsyncMock()
    status = reports.camera_status(tenant, NOW)
    summary = await reports.digest(db, tenant, NOW, narrative=True)
    for result in (status, summary):
        assert "Бот подключён" in result and "Нет ответа" not in result
        assert "Регистратор не передал снимок · OPEN000555" in result
        assert "автоматический повтор через 17 с" in result
        assert "0 из 4 камер" in result and "ИИ анализирует · 0 из 4 камер" in result
        assert "контроль приостановлен" in result and "штрафов нет" in result
        assert "секрет" not in result and "secret" not in result and "private.test" not in result
        assert "Последний снимок · нет данных" in result
    assert "Канал 7" in status
    assert "Нет данных для оценки" in summary and "100/100" not in summary
    db.scalar.assert_not_awaited()


def test_status_counts_only_fresh_analyzed_frames_and_uses_local_time(monkeypatch):
    tenant = Tenant(id="a", name="Салон", timezone="Europe/Moscow")
    cameras = [
        {"stream_status": "online", "analysis_status": state, "last_frame_at": stamp}
        for state, stamp in [
            ("zones_only", (NOW - timedelta(seconds=3)).isoformat()),
            ("unavailable", NOW), ("ready", (NOW - timedelta(seconds=31)).isoformat()),
            ("ready", "invalid"), ("ready", None), ("ready", NOW + timedelta(hours=2)),
        ]
    ]
    monkeypatch.setattr(reports, "cameras_by_salon", lambda: {"a": cameras})
    status = reports.camera_status(tenant, NOW)
    assert "Свежий кадр за 30 с · 2 из 6 камер" in status
    assert "ИИ анализирует · 1 из 6 камер" in status
    assert "ИИ недоступен" in status and "Нет свежего кадра" in status
    assert "Последний снимок · 21.12 12:14:57" in status
    assert "OPEN000555" not in status and "автоматический повтор" not in status
    cameras.clear()
    assert "Нет подключённых камер" in reports.camera_status(tenant, NOW)


def test_connected_camera_is_distinct_from_active_redbook_and_offline(monkeypatch):
    tenant = Tenant(id="a", name="Салон", timezone="Europe/Moscow")
    camera = {"stream_status": "online", "last_frame_at": NOW, "analysis_status": "zones_only",
              "zones_configured": False}
    cameras = [
        camera,
        {"stream_status": "offline", "hik_channel_online": False},
        {"stream_status": "timeout", "hik_channel_online": True, "last_error": "OPEN000555"},
    ]
    monkeypatch.setattr(reports, "cameras_by_salon", lambda: {"a": cameras})
    status = reports.camera_status(tenant, NOW)
    assert "зоны не размечены" in status and "нет свежих проверок" in status
    assert "Канал офлайн" in status and "В сети, снимок не получен" in status
    camera.update(zones_configured=True, last_rule_check_at=NOW - timedelta(seconds=40))
    assert not reports.has_checks(cameras, NOW)
    camera.update(last_rule_check_at=NOW.isoformat())
    assert "Проверка правил · 1 из 3 камер · 12:15:00" in reports.camera_status(tenant, NOW)


async def test_manual_delivery_check_queues_one_fixed_message_even_after_hours(tg, monkeypatch):
    monkeypatch.setattr(telegram, "current", SimpleNamespace(username="DemoBot"))
    monkeypatch.setattr(outbox, "read_photo", AsyncMock(side_effect=AssertionError))
    async with tg.sessions.begin() as db:
        tenant = await db.get(Tenant, "a")
        tenant.closed = True
    path = BASE + "/targets/1/test?tenant_id=a"
    # Neither viewing settings nor issuing a link should send a test.
    assert (await tg.c.get(BASE + "/targets")).status_code == 200
    assert (await tg.c.get(BASE + "/logs")).json()["logs"] == []
    result = await tg.c.post(path, json={"chat_id": "4", "body": "Do not forward", "alert_id": tg.alert_id})
    assert result.status_code == 202
    job = result.json()
    assert job["kind"] == "test" and job["target_id"] == 1 and job["status"] == "pending"
    assert job["alert_id"] is None and "chat_id" not in job
    tg.api.call.assert_not_awaited()
    duplicate = await tg.c.post(path)
    assert duplicate.status_code == 429 and 0 < int(duplicate.headers["Retry-After"]) <= 60
    assert await outbox.deliver_one(tg.api)
    assert not await outbox.deliver_one(tg.api)
    tg.api.call.assert_awaited_once_with(
        "sendMessage", chat_id="1", parse_mode="HTML", protect_content=True, text=outbox.TEST_BODY + "\nСалон a · Смена",
    )
    outbox.read_photo.assert_not_awaited()
    logs = (await tg.c.get(BASE + "/logs")).json()["logs"]
    assert len(logs) == 1 and logs[0]["status"] == "sent" and logs[0]["sent_at"]
    assert logs[0]["id"] == job["id"] and logs[0]["attempts"] == 1
    async with tg.sessions() as db:
        assert (await db.scalars(select(Alert.id))).all() == [tg.alert_id]


async def test_check_denies_unauthorized_inactive_and_unavailable_targets(tg, monkeypatch):
    path = BASE + "/targets/1/test"
    monkeypatch.setattr(telegram, "current", None)
    assert (await tg.c.post(path)).status_code == 503
    monkeypatch.setattr(telegram, "current", SimpleNamespace(username="DemoBot"))
    assert (await tg.c.post(path + "?tenant_id=b")).status_code == 403
    assert (await tg.c.post(BASE + "/targets/4/test")).status_code == 404
    assert (await tg.c.post(BASE + "/targets/5/test")).status_code == 404
    tg.ctx.role = "viewer"
    assert (await tg.c.post(path)).status_code == 403
    tg.ctx.role = "admin"
    tg.ctx.user_id = "person"
    tg.ctx.telegram_role = "admin"
    assert (await tg.c.post(path)).status_code == 404
    async with tg.sessions.begin() as db:
        tenant = await db.get(Tenant, "a")
        tenant.is_active = False
    tg.ctx.telegram_role = None
    assert (await tg.c.post(path)).status_code == 404
    tg.ctx.role = "superadmin"
    assert (await tg.c.post(BASE + "/targets/5/test?tenant_id=a")).status_code == 404
    assert not await outbox.deliver_one(tg.api)
    tg.api.call.assert_not_awaited()


async def test_link_receipt_and_delivery_log_visible_only_to_owner(tg, monkeypatch):
    from sentinel.db.models.tenant import User

    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr(EventBus.get(), "_pub", redis)
    monkeypatch.setattr(telegram, "current", SimpleNamespace(username="DemoBot"))
    tg.ctx.user_id = "personal"
    tg.ctx.telegram_role = "owner"
    async with tg.sessions.begin() as db:
        db.add(User(id="personal", tenant_id="a", name="Test", role="admin",
                    email="key@example.invalid", password_hash="disabled",
                    access_key_hash="a" * 64, telegram_role="owner"))
    issued = (await tg.c.post(BASE + "/invites", json={"role": "owner"})).json()
    token = issued["url"].split("?start=")[1]
    reference = issued["invite_id"]
    assert len(reference) == 64 and token not in reference
    path = BASE + "/targets?invite_id=" + reference
    assert (await tg.c.get(path)).json()["connected_target_id"] is None
    redis.getdel.return_value = redis.set.await_args.args[1]
    await commands.message(tg.api, {
        "chat": {"id": 88, "type": "private"}, "from": {"id": 88}, "text": f"/start {token}",
    }, "DemoBot")
    key, target_id = redis.set.await_args.args
    assert key == "tg:linked:" + reference
    redis.get.return_value = str(target_id)
    result = (await tg.c.get(path)).json()
    assert result["connected_target_id"] == target_id == result["targets"][0]["id"]
    assert len(result["targets"]) == 1
    assert not await outbox.deliver_one(tg.api)
    check = BASE + f"/targets/{target_id}/test"
    assert (await tg.c.post(check)).status_code == 202
    tg.api.call.side_effect = TelegramError(403)
    assert await outbox.deliver_one(tg.api)
    logs = (await tg.c.get(BASE + "/logs")).json()["logs"]
    assert len(logs) == 1 and logs[0]["status"] == "failed" and logs[0]["last_error"] == "Telegram 403"
    tg.ctx.user_id = "different"
    assert (await tg.c.get(path)).json()["connected_target_id"] is None
    assert (await tg.c.get(BASE + "/logs")).json()["logs"] == []
    assert (await tg.c.post(check)).status_code == 404


async def test_check_delivery_cancelled_if_unlinked_before_processing(tg, monkeypatch):
    monkeypatch.setattr(telegram, "current", SimpleNamespace(username="DemoBot"))
    assert (await tg.c.post(BASE + "/targets/1/test")).status_code == 202
    assert (await tg.c.delete(BASE + "/targets/1")).status_code == 200
    assert await outbox.deliver_one(tg.api)
    tg.api.call.assert_not_awaited()
    assert (await tg.c.get(BASE + "/logs")).json()["logs"][0]["status"] == "cancelled"


async def _stale_card(tg, monkeypatch, *, closed=False):
    """Advance the clock without sleeping or calling Telegram."""
    async with tg.sessions.begin() as db:
        await outbox.queue_incident(db, await db.get(Alert, tg.alert_id))
        if closed:
            (await db.get(Tenant, "a")).closed = True
    when = tg.now + timedelta(seconds=31)
    clock = SimpleNamespace(now=lambda tz: when)
    monkeypatch.setattr(outbox, "datetime", clock)
    assert await outbox.deliver_one(tg.api)
    tg.api.call.assert_not_awaited()
    async with tg.sessions() as db:
        job = (await db.scalars(select(Job))).one()
        assert job.status == "cancelled" and job.attempts == 1
        assert (job.last_error == outbox.STALE_CONFIRMATION) is not closed
    return job.id, clock


async def test_stale_first_send_waits_for_new_frame_and_keeps_retry_budget(tg, monkeypatch):
    job_id, clock = await _stale_card(tg, monkeypatch)
    now = tg.now + timedelta(seconds=40)
    clock.now = lambda tz: now
    async with tg.sessions.begin() as db:
        row = await db.get(Alert, tg.alert_id)
        # Replaying the same observation or one captured before cancellation cannot re-arm a card.
        await outbox.queue_incident(db, row)
        row.last_seen_at = tg.now + timedelta(seconds=30)
        await outbox.queue_incident(db, row)
    assert not await outbox.deliver_one(tg.api)
    async with tg.sessions.begin() as db:
        row = await db.get(Alert, tg.alert_id)
        row.last_seen_at = now
        await outbox.queue_incident(db, row)
        await outbox.queue_incident(db, row)
    assert await outbox.deliver_one(tg.api)
    assert not await outbox.deliver_one(tg.api)
    tg.api.call.assert_awaited_once()
    assert tg.api.call.await_args.kwargs["chat_id"] == "1"
    async with tg.sessions() as db:
        job = (await db.scalars(select(Job))).one()
        assert job.id == job_id and job.status == "sent" and job.message_id == 99
        assert job.attempts == 2 and not job.last_error


@pytest.mark.parametrize("reason", [
    "quiet_cancel", "closed", "reviewed", "ended", "wrong_chat", "wrong_role",
    "deleted", "replaced", "attempts", "message_id", "sent_at", "failed",
])
async def test_fresh_frame_never_revives_other_cancellations(tg, monkeypatch, reason):
    job_id, clock = await _stale_card(tg, monkeypatch, closed=reason == "quiet_cancel")
    now = tg.now + timedelta(seconds=40)
    clock.now = lambda tz: now
    async with tg.sessions.begin() as db:
        job = await db.get(Job, job_id)
        row = await db.get(Alert, tg.alert_id)
        target = await db.get(Target, job.target_id)
        row.last_seen_at = now
        if reason in ("quiet_cancel", "closed"):
            (await db.get(Tenant, "a")).closed = reason == "closed"
        elif reason == "reviewed":
            row.status = "acknowledged"
        elif reason == "ended":
            row.ended_at = now
        elif reason == "wrong_chat":
            job.dedupe_key = f"incident:{tg.alert_id}:999"
        elif reason == "wrong_role":
            job.kind = "manager"
        elif reason in ("deleted", "replaced"):
            await db.delete(target)
            await db.flush()
            if reason == "replaced":
                db.add(Target(tenant_id="a", chat_id="1", role="admin", label="Other"))
        elif reason == "attempts":
            job.attempts = outbox.MAX_ATTEMPTS
        elif reason == "message_id":
            job.message_id = 123
        elif reason == "sent_at":
            job.sent_at = now
        elif reason == "failed":
            job.status = "failed"
        await db.flush()
        await outbox.queue_incident(db, row)
    async with tg.sessions() as db:
        job = await db.get(Job, job_id)
        assert job.status == ("failed" if reason == "failed" else "cancelled")


async def test_capture_failure_is_not_an_offline_diagnosis(tg, monkeypatch):
    monkeypatch.setattr(EventBus.get(), "_pub", None)
    await outbox.camera_health("a", "camera", "timeout", "OPEN000556")
    assert await outbox.deliver_one(tg.api)
    tg.api.call.assert_awaited_once()
    call = tg.api.call.await_args.kwargs
    assert call["chat_id"] == "6"
    assert "OPEN000556" in call["text"] and "не удалось сделать снимок" in call["text"]
    assert "Нет связи" not in call["text"] and "не в сети" not in call["text"]


async def test_disputed_are_visible_on_request_without_push_or_penalty(tg, monkeypatch):
    monkeypatch.setattr(telegram.cfg, "FRONTEND_URL", "https://salon.test/")
    monkeypatch.setattr(reports, "cameras_by_salon", lambda: {})
    async with tg.sessions.begin() as db:
        row = await db.get(Alert, tg.alert_id)
        row.status = "disputed"
        row.zone_name = "Чай <зал> & 1"
        row.description = "PRIVATE описание"
        other = incident("b", tg.now)
        other.status, other.zone_name = "disputed", "PRIVATE другой салон"
        db.add(other)
    for command in ("🔔 Замечания", "/history"):
        tg.api.call.reset_mock()
        await commands.message(tg.api, {
            "chat": {"id": 1, "type": "private"}, "from": {"id": 1}, "text": command,
        }, "bot")
        tg.api.call.assert_awaited_once()
        options = tg.api.call.await_args.kwargs
        assert options["link_preview_options"]["is_disabled"]
        reply = options["text"]
        assert "На проверке · без штрафа" in reply and "Чай &lt;зал&gt; &amp; 1" in reply
        assert f'<a href="https://salon.test/?incident={tg.alert_id}">Открыть</a>' in reply
        assert "Замечаний нет" not in reply and "PRIVATE" not in reply
    async with tg.sessions() as db:
        assert not await db.scalar(select(Job.id))


async def test_service_counts_are_local_to_each_salon_and_day(tg, monkeypatch):
    # 00:01 in Moscow. Two alerts belong to different days despite the same UTC date.
    now = NOW.replace(hour=21, minute=1)
    monkeypatch.setattr(commands, "datetime", SimpleNamespace(now=lambda tz: now))
    camera = {
        "stream_status": "online", "last_frame_at": now, "last_rule_check_at": now,
        "analysis_status": "ready", "reception_timer": {"state": "occupied"},
    }
    monkeypatch.setattr(reports, "cameras_by_salon", lambda: {"a": [camera], "b": [camera]})
    async with tg.sessions.begin() as db:
        row = await db.get(Alert, tg.alert_id)
        row.created_at = now - timedelta(seconds=10)
        yesterday = incident(now=now, age=120)
        pending = incident(now=now, age=20)
        dismissed = incident(now=now, age=30)
        pending.status = yesterday.status = "disputed"
        dismissed.status = "false_positive"
        db.add_all([pending, yesterday, dismissed, Target(chat_id="1", role="support", label="Тех")])
    own, other = await commands._report("1", "/status")
    assert "Салон a" in own and "замечаний 1 · на проверке без штрафа 1" in own
    assert "ИИ видит сотрудника" in own
    assert "Салон b" in other and "Сегодня" not in other and "Стойка" not in other
    tech, = await commands._report("6", "/status")
    assert "Сегодня" not in tech and "Стойка" not in tech
    for cmd in ("/alerts", "/history", "/summary"):
        assert await commands._report("6", cmd) == ["Для этой роли доступны только технические уведомления."]
    summary, = await commands._report("1", "/summary")
    assert "Замечаний 1 · критичных 1" in summary and "На проверке · без штрафа · 1" in summary
    assert "Салон b" not in summary


async def test_large_review_feed_preserves_complete_links_and_open_items(tg, monkeypatch):
    monkeypatch.setattr(telegram.cfg, "FRONTEND_URL", "https://salon.test")
    async with tg.sessions.begin() as db:
        for i in range(25):
            row = incident(now=tg.now, age=i)
            row.description = "&" * 130
            row.zone_name = "<" * 40
            row.status = "new" if i < 15 else "disputed"
            db.add(row)
        await db.flush()
        salon = await db.get(Tenant, "a")
        for history in (False, True):
            reply = await reports.incidents(db, salon, history)
            assert "На проверке · без штрафа" in reply and "Новое" in reply
            assert len(reply) <= 4096 and "Остальные данные" in reply
            assert reply.count("<a ") == reply.count("</a>") == 3
            assert reply.count("<b>") == reply.count("</b>")
        monkeypatch.setattr(telegram.cfg, "FRONTEND_URL", "http://localhost:3000")
        assert "href" not in await reports.incidents(db, salon, False)


async def test_stale_personal_binding_cannot_read_or_receive_reports(tg):
    from sentinel.db.models.tenant import User

    async with tg.sessions.begin() as db:
        db.add(User(
            id="revoked", tenant_id="a", name="Test", role="admin", telegram_role="manager",
            email="disabled@example.invalid", password_hash="disabled",
            access_key_hash="a" * 64, is_active=False,
        ))
        await db.flush()
        (await db.get(Target, 2)).user_id = "revoked"
    for cmd in ("/status", "/alerts", "/history", "/summary"):
        assert not await commands._report("2", cmd)
    await reports.plan_reports(NOW.replace(hour=20, minute=58))
    async with tg.sessions() as db:
        assert set(await db.scalars(select(Job.target_id).where(Job.kind == "evening"))) == {3, 4}


async def test_personal_secondary_role_needs_same_chat_and_active_key_on_delivery(tg):
    from sentinel.db.models.tenant import User

    async with tg.sessions.begin() as db:
        db.add(User(
            id="pilot", tenant_id="a", name="Test", role="admin", telegram_role="admin",
            email="pilot@example.invalid", password_hash="disabled",
            access_key_hash="a" * 64, is_active=True,
        ))
        await db.flush()
        for i in (1, 2):
            (await db.get(Target, i)).user_id = "pilot"
        assert [x.id for x in await outbox.recipients(db, "a", ["admin", "manager"])] == [1]
        (await db.get(Target, 2)).chat_id = "1"
        assert [x.id for x in await outbox.recipients(db, "a", ["admin", "manager"])] == [1, 2]
        await outbox.queue_incident(db, await db.get(Alert, tg.alert_id))
    await reports.plan_reports(NOW.replace(hour=20, minute=58))
    async with tg.sessions.begin() as db:
        assert await db.scalar(select(Job.id).where(Job.kind == "evening", Job.target_id == 2))
        (await db.get(User, "pilot")).is_active = False
    while await outbox.deliver_one(tg.api):
        pass
    assert all(call.kwargs["chat_id"] != "1" for call in tg.api.call.await_args_list)
    assert not await commands._report("1", "/status")
