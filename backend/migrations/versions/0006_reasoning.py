"""Reasoning carry-over: per-model reasoning settings and the reasoning text of assistant messages.

Revision ID: 0006_reasoning
Revises: 0005_delivery_tasks
Create Date: 2026-12-10
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_reasoning"
down_revision = "0005_delivery_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("llm_models") as batch:
        batch.add_column(sa.Column("reasoning_effort", sa.String(20)))
        batch.add_column(sa.Column("carry_reasoning", sa.Boolean()))
    with op.batch_alter_table("agent_messages") as batch:
        batch.add_column(sa.Column("reasoning", sa.Text()))


def downgrade() -> None:
    with op.batch_alter_table("agent_messages") as batch:
        batch.drop_column("reasoning")
    with op.batch_alter_table("llm_models") as batch:
        batch.drop_column("carry_reasoning")
        batch.drop_column("reasoning_effort")
