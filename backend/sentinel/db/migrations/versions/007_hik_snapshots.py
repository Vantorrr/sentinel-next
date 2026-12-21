"""Hik-Connect snapshot sources, independent of expiring HLS links."""
from alembic import op
import sqlalchemy as sa

revision = "007"
down_revision = "006_edge_events"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("cameras", sa.Column("source_type", sa.String(24), nullable=False, server_default="stream"))
    op.add_column("cameras", sa.Column("hik_team", sa.String(64), nullable=False, server_default="waithaispa"))
    op.add_column("cameras", sa.Column("hik_serial", sa.String(64)))
    op.add_column("cameras", sa.Column("hik_channel", sa.Integer()))
    op.add_column("cameras", sa.Column("poll_interval_sec", sa.Integer(), nullable=False, server_default="5"))
    op.create_unique_constraint("uq_hik_channel", "cameras", ["hik_team", "hik_serial", "hik_channel"])


def downgrade():
    op.drop_constraint("uq_hik_channel", "cameras", type_="unique")
    for name in ("poll_interval_sec", "hik_channel", "hik_serial", "hik_team", "source_type"):
        op.drop_column("cameras", name)
