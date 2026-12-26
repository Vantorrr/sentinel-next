"""Short-lived, anonymous observations from a calibrated reception camera."""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.db.base import Base


class DeskCheck(Base):
    __tablename__ = "desk_checks"
    __table_args__ = (
        CheckConstraint(
            "state IN ('occupied', 'uncertain', 'counting', 'confirmed')", name="ck_desk_checks_state",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True, index=True)
    camera_id: Mapped[str] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True)
    state: Mapped[str] = mapped_column(String(12))
    gap: Mapped[bool] = mapped_column(Boolean)
    veto: Mapped[bool] = mapped_column(Boolean)
