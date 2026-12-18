"""Conversation sequencing and ownership snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "bc84a83c1fe2"
down_revision = "e827db39ac12"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("inbound_count", "ownership_generation"):
        op.add_column(
            "conversations",
            sa.Column(name, sa.Integer(), nullable=False, server_default="0"),
        )
    op.add_column(
        "conversations",
        sa.Column("staff_owned", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column("messages", sa.Column("acceptance_sequence", sa.Integer()))
    op.create_unique_constraint(
        "uq_message_acceptance", "messages", ["conversation_id", "acceptance_sequence"]
    )
    op.add_column("ai_processing", sa.Column("ownership_generation", sa.Integer()))


def downgrade():
    op.drop_column("ai_processing", "ownership_generation")
    op.drop_constraint("uq_message_acceptance", "messages", type_="unique")
    op.drop_column("messages", "acceptance_sequence")
    for name in ("staff_owned", "ownership_generation", "inbound_count"):
        op.drop_column("conversations", name)
