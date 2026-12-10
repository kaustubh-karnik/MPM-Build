"""LLM providers, models, role assignments and usage.

Revision ID: 0002_llm_providers
Revises: 0001_initial
Create Date: 2026-12-10
"""
import sqlalchemy as sa
from alembic import op

revision = "0002_llm_providers"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "llm_providers",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("preset", sa.String(50), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("last_test_at", sa.DateTime()),
        sa.Column("last_test_ok", sa.Boolean()),
        sa.Column("last_test_error", sa.Text()),
    )

    op.create_table(
        "llm_models",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "provider_id", sa.String(32), sa.ForeignKey("llm_providers.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("model_id", sa.String(300), nullable=False),
        sa.Column("display_name", sa.String(300)),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("context_window", sa.Integer()),
        sa.Column("max_output_tokens", sa.Integer()),
        sa.Column("supports_tools", sa.Boolean()),
        sa.Column("supports_streaming", sa.Boolean()),
        sa.Column("supports_vision", sa.Boolean()),
        sa.Column("input_price_per_mtok", sa.Float()),
        sa.Column("output_price_per_mtok", sa.Float()),
        sa.Column("last_probe_at", sa.DateTime()),
        sa.Column("last_probe_error", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("provider_id", "model_id", name="uq_llm_models_provider_model"),
    )
    op.create_index("ix_llm_models_provider_id", "llm_models", ["provider_id"])

    op.create_table(
        "llm_role_assignments",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("model_ref", sa.String(32), sa.ForeignKey("llm_models.id", ondelete="CASCADE"), nullable=False),
        sa.UniqueConstraint("role", "position", name="uq_llm_role_position"),
    )
    op.create_index("ix_llm_role_assignments_role", "llm_role_assignments", ["role"])

    op.create_table(
        "llm_usage",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("provider_id", sa.String(32)),
        sa.Column("provider_name", sa.String(200), nullable=False),
        sa.Column("model_id", sa.String(300), nullable=False),
        sa.Column("role", sa.String(20)),
        sa.Column("purpose", sa.String(100)),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float()),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("success", sa.Boolean(), nullable=False),
        sa.Column("error_kind", sa.String(40)),
    )
    op.create_index("ix_llm_usage_created_at", "llm_usage", ["created_at"])
    op.create_index("ix_llm_usage_provider_id", "llm_usage", ["provider_id"])


def downgrade() -> None:
    op.drop_table("llm_usage")
    op.drop_table("llm_role_assignments")
    op.drop_table("llm_models")
    op.drop_table("llm_providers")
