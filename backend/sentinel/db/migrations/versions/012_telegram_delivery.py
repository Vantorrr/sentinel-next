"""First successful Telegram send. Edits make legacy send times unknowable."""

from alembic import op
import sqlalchemy as sa

revision = "012"
down_revision = "011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("notification_logs", sa.Column("first_sent_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("notification_logs", "first_sent_at")
