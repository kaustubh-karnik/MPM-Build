"""GitHub/Jira integrations, task and delivery state on sessions, and the per-project task queue.

Revision ID: 0005_delivery_tasks
Revises: 0004_context_memory
Create Date: 2026-12-10
"""
import sqlalchemy as sa
from alembic import op

revision = "0005_delivery_tasks"
down_revision = "0004_context_memory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "integrations",
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    with op.batch_alter_table("agent_sessions") as batch:
        batch.add_column(sa.Column("task", sa.JSON()))
        batch.add_column(sa.Column("delivery", sa.JSON()))
    op.create_table(
        "task_queue",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("source", sa.JSON(), nullable=False),
        sa.Column("mode", sa.String(20)),
        sa.Column("model_ref", sa.String(32)),
        sa.Column("budget_usd", sa.Float()),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("session_id", sa.String(32)),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime()),
    )
    op.create_index("ix_task_queue_project_id", "task_queue", ["project_id"])
    op.create_index("ix_task_queue_status", "task_queue", ["status"])


def downgrade() -> None:
    op.drop_index("ix_task_queue_status", "task_queue")
    op.drop_index("ix_task_queue_project_id", "task_queue")
    op.drop_table("task_queue")
    with op.batch_alter_table("agent_sessions") as batch:
        batch.drop_column("delivery")
        batch.drop_column("task")
    op.drop_table("integrations")
