"""Context management (masked tool results, cache totals) and repo-memory suggestions.

Revision ID: 0004_context_memory
Revises: 0003_agent_core
Create Date: 2026-12-10
"""
import sqlalchemy as sa
from alembic import op

revision = "0004_context_memory"
down_revision = "0003_agent_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("agent_messages") as batch:
        batch.add_column(sa.Column("masked", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("ok", sa.Boolean()))
    with op.batch_alter_table("agent_sessions") as batch:
        batch.add_column(sa.Column("cache_read_tokens", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("cache_write_tokens", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "memory_suggestions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("session_id", sa.String(32), sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("section", sa.String(40), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("why", sa.Text()),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("untrusted", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("decided_at", sa.DateTime()),
    )
    op.create_index("ix_memory_suggestions_session_id", "memory_suggestions", ["session_id"])
    op.create_index("ix_memory_suggestions_status", "memory_suggestions", ["status"])


def downgrade() -> None:
    op.drop_index("ix_memory_suggestions_status", "memory_suggestions")
    op.drop_index("ix_memory_suggestions_session_id", "memory_suggestions")
    op.drop_table("memory_suggestions")
    with op.batch_alter_table("agent_sessions") as batch:
        batch.drop_column("cache_write_tokens")
        batch.drop_column("cache_read_tokens")
    with op.batch_alter_table("agent_messages") as batch:
        batch.drop_column("ok")
        batch.drop_column("masked")
