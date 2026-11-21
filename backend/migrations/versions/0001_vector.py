"""Enable vector extension; no business schema in Phase 1."""

from alembic import op

revision = "0001_vector"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")


def downgrade() -> None:
    # Preserve the shared extension to avoid destroying future dependent data.
    pass
