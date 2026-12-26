"""Private volume. The original Hik URL and the volume key never reach API consumers."""

from __future__ import annotations

import asyncio
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from loguru import logger

from sentinel.core.config import get_settings
from sentinel.db.models.person import Alert

cfg = get_settings()
_KEY = re.compile("[a-f0-9]{32}")


def evidence_cutoff() -> datetime:
    return datetime.now(UTC) - timedelta(days=cfg.EVIDENCE_TTL_DAYS)


def _write(key: str, jpeg: bytes) -> None:
    root = Path(cfg.EVIDENCE_DIR)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    name = root / f"{key}.jpg"
    with os.fdopen(os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(jpeg)


async def attach_photo(alert: Alert, jpeg: bytes) -> None:
    if not jpeg.startswith(b"\xff\xd8\xff") or not jpeg.endswith(b"\xff\xd9"):
        logger.warning("Skipped invalid incident photo for alert {}", alert.id)
        return
    key = uuid4().hex
    try:
        await asyncio.to_thread(_write, key, jpeg)
    except OSError as exc:
        # Keep the text alert even if the volume is temporarily unavailable.
        logger.error("Could not save incident photo: {}", type(exc).__name__)
        return
    alert.snapshot_key = key
    alert.snapshot_url = f"/api/v1/analytics/alerts/{alert.id}/snapshot"


async def read_photo(alert: Alert) -> bytes | None:
    if not _KEY.fullmatch(alert.snapshot_key or "") or alert.created_at <= evidence_cutoff():
        return None
    path = Path(cfg.EVIDENCE_DIR) / f"{alert.snapshot_key}.jpg"
    try:
        return await asyncio.to_thread(path.read_bytes)
    except OSError:
        return None


def purge_expired_files(cutoff: datetime) -> None:
    """Also delete orphaned photos after a rollback or a tenant deletion."""
    for photo in Path(cfg.EVIDENCE_DIR).glob("*.jpg"):
        if not _KEY.fullmatch(photo.stem):
            continue
        try:
            if photo.stat().st_mtime <= cutoff.timestamp():
                photo.unlink(missing_ok=True)
        except FileNotFoundError:
            continue
