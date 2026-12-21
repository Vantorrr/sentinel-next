"""Telegram lifecycle. Polling, delivery and scheduling have independent loops."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
from loguru import logger
from sqlalchemy import text

from sentinel.core.config import get_settings
from sentinel.core.events import EventBus
from sentinel.db.base import AsyncSessionLocal
from sentinel.services.notifications import commands
from sentinel.services.notifications.client import (
    ALLOWED_UPDATES,
    TelegramAPI,
    TelegramError,
    webhook_enabled,
)
from sentinel.services.notifications.outbox import (
    camera_health as camera_health,
    deliver_one,
    queue_incident as queue_incident,
)
from sentinel.services.notifications.reports import plan_reports

cfg = get_settings()
current: TelegramNotifier | None = None


def _cache():
    redis = EventBus.get()._pub
    if redis is None:
        raise RuntimeError("Redis unavailable")
    return redis


class TelegramNotifier:
    def __init__(self) -> None:
        self.api: TelegramAPI
        self.username = ""
        self.bot_id = 0

    async def run(self) -> None:
        global current
        if not cfg.TELEGRAM_BOT_TOKEN:
            return
        if cfg.TELEGRAM_WEBHOOK_URL and not webhook_enabled():
            logger.error("Telegram disabled: expected HTTPS webhook URL and 32–256 character secret")
            return
        async with httpx.AsyncClient(timeout=12) as client:
            self.api = TelegramAPI(client, cfg.TELEGRAM_BOT_TOKEN)
            current = self
            try:
                while not self.username:
                    try:
                        me = await self.api.call("getMe")
                        self.bot_id = me["id"]
                        await self._configure()
                        self.username = me["username"]
                    except Exception as exc:
                        logger.warning("Telegram setup failed: {}", type(exc).__name__)
                        await asyncio.sleep(max(15, getattr(exc, "retry_after", 0)))
                logger.info("Telegram bot @{} ready", self.username)
                async with asyncio.TaskGroup() as tasks:
                    if not webhook_enabled():
                        tasks.create_task(self._loop(self._poll_once, 0), name="telegram-poll")
                    tasks.create_task(self._loop(self._deliver, 0), name="telegram-delivery")
                    tasks.create_task(self._loop(self._schedule, 60), name="telegram-reports")
            finally:
                current = None

    async def _configure(self) -> None:
        if webhook_enabled():
            await self.api.call("setWebhook", url=cfg.TELEGRAM_WEBHOOK_URL,
                                secret_token=cfg.TELEGRAM_WEBHOOK_SECRET,
                                allowed_updates=ALLOWED_UPDATES)
        else:
            info = await self.api.call("getWebhookInfo")
            if info.get("url"):
                # Never remove an unrelated bot integration on startup.
                if not info["url"].endswith("/api/v1/notifications/telegram/webhook"):
                    raise RuntimeError("Foreign webhook is active")
                await self.api.call("deleteWebhook", drop_pending_updates=False)

    async def _loop(self, action, delay: float) -> None:
        while True:
            try:
                await action()
                await asyncio.sleep(delay)
            except Exception as exc:
                logger.warning("Telegram {} failed: {}", action.__name__, type(exc).__name__)
                await asyncio.sleep(max(5, getattr(exc, "retry_after", 0)))

    async def _deliver(self) -> None:
        if not await deliver_one(self.api):
            await asyncio.sleep(1)

    async def _schedule(self) -> None:
        now = datetime.now(UTC)
        if await _cache().set(f"tg:{self.bot_id}:reports", "1", nx=True, ex=55):
            await plan_reports(now)

    async def _poll_once(self) -> None:
        # Postgres releases this transaction-level lock on cancellation, connection
        # loss or normal commit. Other replicas cannot overlap getUpdates calls.
        async with AsyncSessionLocal.begin() as db:
            leader = await db.scalar(text(
                "SELECT pg_try_advisory_xact_lock(:bot_id)"
            ), {"bot_id": -self.bot_id})
            if leader:
                redis = _cache()
                key = f"tg:{self.bot_id}:offset"
                offset = int(await redis.get(key) or 0)
                updates = await self.api.call(
                    "getUpdates", offset=offset, allowed_updates=ALLOWED_UPDATES,
                    timeout=5, limit=20,
                )
                for item in updates:
                    await self.process(item)
                    await redis.set(key, item["update_id"] + 1, ex=86400 * 2)
                return
        await asyncio.sleep(2)

    async def process(self, item: dict) -> None:
        redis = _cache()
        key = f"tg:{self.bot_id}:update:{item['update_id']}"
        if not await redis.set(key, "working", nx=True, ex=60):
            return
        try:
            if "callback_query" in item:
                await commands.callback(self.api, item["callback_query"])
            elif "message" in item:
                await commands.message(self.api, item["message"], self.username)
        except TelegramError as exc:
            if exc.transient:
                await redis.delete(key)
                raise
            logger.warning("Telegram update rejected: {}", exc.code)
        except Exception:
            await redis.delete(key)
            raise
        await redis.set(key, "done", ex=86400 * 2)
