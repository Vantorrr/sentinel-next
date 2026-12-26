"""One revocable access key per operator, with linked Telegram subscriptions."""

from alembic import op
import sqlalchemy as sa

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("access_key_hash", sa.String(64)))
    op.add_column("users", sa.Column("telegram_role", sa.String(16)))
    op.create_unique_constraint("uq_users_access_key_hash", "users", ["access_key_hash"])
    op.add_column("notification_targets", sa.Column(
        "user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"),
    ))
    op.create_index("ix_notification_targets_user_id", "notification_targets", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_notification_targets_user_id", table_name="notification_targets")
    op.drop_column("notification_targets", "user_id")
    op.drop_constraint("uq_users_access_key_hash", "users", type_="unique")
    op.drop_column("users", "telegram_role")
    op.drop_column("users", "access_key_hash")
