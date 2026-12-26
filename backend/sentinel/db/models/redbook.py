"""Network standards and optional salon/camera overrides."""

from sqlalchemy import JSON, Boolean, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.db.base import Base


class RedbookRule(Base):
    __tablename__ = "redbook_rules"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    chapter: Mapped[str] = mapped_column(String(128))
    source_ref: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    action_hint: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(16))
    score_penalty: Mapped[int] = mapped_column(Integer)
    detector_type: Mapped[str] = mapped_column(String(16))
    zone_types: Mapped[list[str]] = mapped_column(JSON)
    params_json: Mapped[dict] = mapped_column(JSON)
    schedule_policy: Mapped[str] = mapped_column(String(32))


class TenantRuleConfig(Base):
    __tablename__ = "tenant_rule_configs"
    __table_args__ = (
        Index("uq_rule_camera", "tenant_id", "code", "camera_id", unique=True),
        Index("uq_rule_salon", "tenant_id", "code", unique=True,
              postgresql_where=text("camera_id IS NULL"), sqlite_where=text("camera_id IS NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(ForeignKey("redbook_rules.code", ondelete="CASCADE"))
    camera_id: Mapped[str | None] = mapped_column(ForeignKey("cameras.id", ondelete="CASCADE"))
    enabled: Mapped[bool] = mapped_column(Boolean)
    params_json: Mapped[dict] = mapped_column(JSON)
