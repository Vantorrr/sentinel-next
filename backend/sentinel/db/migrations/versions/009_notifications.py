"""Multi-recipient Telegram delivery. Preserve previously connected chats."""

from alembic import op
import sqlalchemy as sa

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notification_targets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenants.id", ondelete="CASCADE")),
        sa.Column("chat_id", sa.String(64), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_notification_targets_chat_id", "notification_targets", ["chat_id"])
    op.create_index("uq_target_salon", "notification_targets", ["tenant_id", "chat_id", "role"], unique=True)
    op.create_index("uq_target_network", "notification_targets", ["chat_id", "role"],
                    unique=True, postgresql_where=sa.text("tenant_id IS NULL"))
    op.execute("""
        INSERT INTO notification_targets (tenant_id, chat_id, role, label)
        SELECT id, telegram_chat_id, 'admin', 'Чат салона'
          FROM tenants WHERE telegram_chat_id IS NOT NULL AND telegram_chat_id <> ''
    """)
    op.create_table(
        "notification_logs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenants.id", ondelete="CASCADE")),
        sa.Column("target_id", sa.Integer, sa.ForeignKey("notification_targets.id", ondelete="SET NULL")),
        sa.Column("alert_id", sa.Integer, sa.ForeignKey("alerts.id", ondelete="CASCADE")),
        sa.Column("dedupe_key", sa.String(200), unique=True, nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("body", sa.Text),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_error", sa.String(64)),
        sa.Column("message_id", sa.Integer),
        sa.Column("has_photo", sa.Boolean, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_notification_logs_alert_id", "notification_logs", ["alert_id"])
    op.create_index("ix_delivery_due", "notification_logs", ["status", "next_attempt_at"])
    op.create_index("ix_delivery_tenant", "notification_logs", ["tenant_id", "created_at"])


def downgrade() -> None:
    op.drop_table("notification_logs")
    op.drop_table("notification_targets")
