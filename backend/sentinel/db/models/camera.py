"""Persisted camera configuration — survives server restarts."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.db.base import Base


class CameraRecord(Base):
    __tablename__ = "cameras"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(String(255), default="")
    location_id: Mapped[str] = mapped_column(String(128), default="default")
    fps_inference: Mapped[int] = mapped_column(Integer, default=10)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
    )

    # Hik-Connect / EZVIZ cloud fields (null for RTSP-direct cameras)
    ezviz_serial: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, default=None)
    ezviz_channel: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, default=None)

    # Only the OpenAPI adapter can create these bindings. Never store a capture URL.
    source_type: Mapped[str] = mapped_column(String(24), default="stream", server_default="stream")
    hik_team: Mapped[str] = mapped_column(String(64), default="waithaispa", server_default="waithaispa")
    hik_serial: Mapped[str | None] = mapped_column(String(64))
    hik_channel: Mapped[int | None] = mapped_column(Integer)
    poll_interval_sec: Mapped[int] = mapped_column(Integer, default=5, server_default="5")

    __table_args__ = (UniqueConstraint("hik_team", "hik_serial", "hik_channel", name="uq_hik_channel"),)
