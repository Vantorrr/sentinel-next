"""Bounded reception checks without images, embeddings or person identifiers."""

from alembic import op
import sqlalchemy as sa

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "desk_checks",
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("camera_id", sa.String(64), sa.ForeignKey("cameras.id", ondelete="CASCADE"), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("gap", sa.Boolean(), nullable=False),
        sa.Column("veto", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "checked_at", "camera_id"),
        sa.CheckConstraint(
            "state IN ('occupied', 'uncertain', 'counting', 'confirmed')", name="ck_desk_checks_state",
        ),
    )
    op.create_index("ix_desk_checks_checked_at", "desk_checks", ["checked_at"])


def downgrade() -> None:
    op.drop_table("desk_checks")
