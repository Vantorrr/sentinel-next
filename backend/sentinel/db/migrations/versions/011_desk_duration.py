"""Observed reception time. Historical alerts have no reliable time series."""

from alembic import op
import sqlalchemy as sa

revision = "011"
down_revision = "010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("alerts", sa.Column("absence_started_at", sa.DateTime(timezone=True)))
    op.add_column("alerts", sa.Column("absence_seconds", sa.Integer()))


def downgrade() -> None:
    op.drop_column("alerts", "absence_seconds")
    op.drop_column("alerts", "absence_started_at")
