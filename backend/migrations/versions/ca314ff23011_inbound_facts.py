"""Preserve inbound event time and validated understanding for new processing runs."""

import sqlalchemy as sa
from alembic import op

revision = "ca314ff23011"
down_revision = "12aae8e740bd"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "messages", sa.Column("provider_timestamp", sa.DateTime(timezone=True))
    )
    op.add_column("ai_processing", sa.Column("understanding", sa.JSON()))


def downgrade():
    op.drop_column("ai_processing", "understanding")
    op.drop_column("messages", "provider_timestamp")
