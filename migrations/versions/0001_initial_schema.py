"""Initial SalesPilot PostgreSQL + pgvector schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBEDDING_DIM = 384


def _embedding_column() -> sa.Column:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        return sa.Column("embedding", Vector(EMBEDDING_DIM), nullable=True)
    return sa.Column("embedding", sa.Text(), nullable=True)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "workspaces",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("default_owner", sa.String(120), nullable=False, server_default="Ananya Menon"),
        sa.Column("currency", sa.String(10), nullable=False, server_default="USD"),
        sa.Column("mcp_server_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "require_won_lost_confirmation", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column(
            "require_note_extraction_confirmation",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "users",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("full_name", sa.String(120), nullable=False),
        sa.Column("title", sa.String(120), nullable=False, server_default="Head of BD"),
        sa.Column("role", sa.String(32), nullable=False, server_default="admin"),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_users_workspace_id", "users", ["workspace_id"])
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "deals",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("agency_name", sa.String(200), nullable=False),
        sa.Column("website", sa.String(255), nullable=False, server_default=""),
        sa.Column("vertical", sa.String(160), nullable=False, server_default=""),
        sa.Column("team_size", sa.String(80), nullable=False, server_default=""),
        sa.Column("location", sa.String(160), nullable=False, server_default=""),
        sa.Column("value", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("stage", sa.String(32), nullable=False, server_default="lead"),
        sa.Column("priority", sa.String(16), nullable=False, server_default="medium"),
        sa.Column("primary_contact_id", sa.String(32), nullable=True),
        sa.Column("owner", sa.String(120), nullable=False, server_default="Ananya Menon"),
        sa.Column("created_at", sa.Date(), nullable=False),
        sa.Column("last_interaction_date", sa.Date(), nullable=False),
        sa.Column("next_followup_date", sa.Date(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("closed_reason", sa.Text(), nullable=True),
        _embedding_column(),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_deals_workspace_id", "deals", ["workspace_id"])
    op.create_index("ix_deals_agency_name", "deals", ["agency_name"])
    op.create_index("ix_deals_stage", "deals", ["stage"])
    op.create_index("ix_deals_priority", "deals", ["priority"])
    op.create_index("ix_deals_next_followup_date", "deals", ["next_followup_date"])

    op.create_table(
        "contacts",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "deal_id",
            sa.String(32),
            sa.ForeignKey("deals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("role", sa.String(160), nullable=False, server_default=""),
        sa.Column("agency_name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(64), nullable=False, server_default=""),
        sa.Column("location", sa.String(160), nullable=False, server_default=""),
        sa.Column("last_interaction_date", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_contacts_workspace_id", "contacts", ["workspace_id"])
    op.create_index("ix_contacts_deal_id", "contacts", ["deal_id"])
    op.create_index("ix_contacts_name", "contacts", ["name"])
    op.create_index("ix_contacts_agency_name", "contacts", ["agency_name"])
    op.create_index("ix_contacts_email", "contacts", ["email"])
    op.create_index("ix_contacts_workspace_name", "contacts", ["workspace_id", "name"])

    op.create_table(
        "deal_notes",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "deal_id",
            sa.String(32),
            sa.ForeignKey("deals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("time", sa.String(8), nullable=False, server_default="09:00"),
        sa.Column("author", sa.String(120), nullable=False),
        sa.Column("source", sa.String(32), nullable=False, server_default="manual"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("extracted_action_items", sa.JSON(), nullable=False),
        _embedding_column(),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_deal_notes_workspace_id", "deal_notes", ["workspace_id"])
    op.create_index("ix_deal_notes_deal_id", "deal_notes", ["deal_id"])
    op.create_index("ix_deal_notes_date", "deal_notes", ["date"])

    op.create_table(
        "follow_ups",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "deal_id",
            sa.String(32),
            sa.ForeignKey("deals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "contact_id",
            sa.String(32),
            sa.ForeignKey("contacts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("agency_name", sa.String(200), nullable=False),
        sa.Column("contact_name", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("completed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("completed_at", sa.Date(), nullable=True),
        sa.Column("owner", sa.String(120), nullable=False),
        sa.Column(
            "source_note_id",
            sa.String(32),
            sa.ForeignKey("deal_notes.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source", sa.String(32), nullable=False, server_default="manual"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_follow_ups_workspace_id", "follow_ups", ["workspace_id"])
    op.create_index("ix_follow_ups_deal_id", "follow_ups", ["deal_id"])
    op.create_index("ix_follow_ups_due_date", "follow_ups", ["due_date"])
    op.create_index("ix_follow_ups_completed", "follow_ups", ["completed"])
    op.create_index("ix_followups_workspace_due", "follow_ups", ["workspace_id", "completed", "due_date"])

    op.create_table(
        "pending_confirmations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column(
            "deal_id",
            sa.String(32),
            sa.ForeignKey("deals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source", sa.String(32), nullable=False, server_default="mcp_claude"),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("extraction_mode", sa.String(32), nullable=False, server_default="none"),
        sa.Column("created_by", sa.String(120), nullable=False, server_default="MCP Client"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_pending_confirmations_workspace_id", "pending_confirmations", ["workspace_id"])
    op.create_index("ix_pending_confirmations_deal_id", "pending_confirmations", ["deal_id"])
    op.create_index("ix_pending_confirmations_status", "pending_confirmations", ["status"])

    op.create_table(
        "mcp_tokens",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("label", sa.String(120), nullable=False, server_default="Primary MCP Token"),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("token_prefix", sa.String(16), nullable=False),
        sa.Column("token_last4", sa.String(8), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_by_user_id",
            sa.String(64),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_mcp_tokens_workspace_id", "mcp_tokens", ["workspace_id"])
    op.create_index("ix_mcp_tokens_token_hash", "mcp_tokens", ["token_hash"], unique=True)
    op.create_index("ix_mcp_tokens_is_active", "mcp_tokens", ["is_active"])

    op.create_table(
        "mcp_tool_configs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tool_name", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "tool_name", name="uq_workspace_tool"),
    )
    op.create_index("ix_mcp_tool_configs_workspace_id", "mcp_tool_configs", ["workspace_id"])

    op.create_table(
        "activity_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "deal_id",
            sa.String(32),
            sa.ForeignKey("deals.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("category", sa.String(32), nullable=False, server_default="crm"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_activity_events_workspace_id", "activity_events", ["workspace_id"])
    op.create_index("ix_activity_events_created_at", "activity_events", ["created_at"])

    op.create_table(
        "ai_usage_logs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(64),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "deal_id",
            sa.String(32),
            sa.ForeignKey("deals.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(32), nullable=False, server_default="success"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ai_usage_logs_workspace_id", "ai_usage_logs", ["workspace_id"])
    op.create_index("ix_ai_usage_logs_created_at", "ai_usage_logs", ["created_at"])

    if bind.dialect.name == "postgresql":
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_deals_embedding_hnsw "
            "ON deals USING hnsw (embedding vector_cosine_ops)"
        )
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_deal_notes_embedding_hnsw "
            "ON deal_notes USING hnsw (embedding vector_cosine_ops)"
        )


def downgrade() -> None:
    op.drop_table("ai_usage_logs")
    op.drop_table("activity_events")
    op.drop_table("mcp_tool_configs")
    op.drop_table("mcp_tokens")
    op.drop_table("pending_confirmations")
    op.drop_table("follow_ups")
    op.drop_table("deal_notes")
    op.drop_table("contacts")
    op.drop_table("deals")
    op.drop_table("users")
    op.drop_table("workspaces")
