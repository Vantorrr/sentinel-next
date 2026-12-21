"""Small Telegram transport, with no request URLs or response bodies in errors."""

import json
import re
from typing import Any

import httpx

from sentinel.core.config import get_settings

cfg = get_settings()
ALLOWED_UPDATES = ["message", "callback_query"]


def webhook_enabled() -> bool:
    return cfg.TELEGRAM_WEBHOOK_URL.startswith("https://") and bool(
        re.fullmatch(r"[a-zA-Z0-9_-]{32,256}", cfg.TELEGRAM_WEBHOOK_SECRET)
    )


class TelegramError(Exception):
    def __init__(self, code: int, retry_after: int = 0):
        self.code = code
        self.retry_after = retry_after
        super().__init__(f"Telegram {code}" if code else "Telegram network error")

    @property
    def transient(self) -> bool:
        return self.code in (0, 408, 429) or self.code >= 500


class TelegramAPI:
    def __init__(self, http: httpx.AsyncClient, token: str):
        self._http = http
        self._url = f"https://api.telegram.org/bot{token}/"

    async def call(self, method: str, *, photo: bytes | None = None, **data: Any) -> Any:
        try:
            if photo:
                fields = {
                    key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, bool))
                    else str(value)
                    for key, value in data.items()
                }
                response = await self._http.post(
                    self._url + method, data=fields,
                    files={"photo": ("incident.jpg", photo, "image/jpeg")},
                )
            else:
                response = await self._http.post(self._url + method, json=data)
        except httpx.HTTPError:
            raise TelegramError(0) from None

        try:
            body = response.json()
        except ValueError:
            raise TelegramError(response.status_code if response.is_error else 0) from None
        if response.is_success and body.get("ok"):
            return body.get("result")
        if method.startswith("editMessage") and "message is not modified" in body.get("description", ""):
            return True
        raise TelegramError(
            body.get("error_code", response.status_code),
            body.get("parameters", {}).get("retry_after", 0),
        )

    async def may_manage(self, chat: dict, user: dict) -> bool:
        if not user.get("id") or not chat.get("id") or user.get("is_bot"):
            return False
        if chat.get("type") == "private":
            return user["id"] == chat["id"]
        if chat.get("type") not in {"group", "supergroup"}:
            return False
        try:
            member = await self.call("getChatMember", chat_id=chat["id"], user_id=user["id"])
        except TelegramError:
            return False
        return member.get("status") in {"administrator", "creator"}
