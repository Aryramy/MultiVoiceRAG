"""Chat: the answer model and retention, conversations, messages, citations, answer reports,
usage events, and a per-member daily question quota.

Every new table is a tenant table with forced row-level security. Sent answers, their citations,
reports and usage events can be added and removed but never changed by the app role, so an
answer cannot be rewritten after it was shown.
"""

import os
import re

import sqlalchemy as sa
from alembic import op
from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

WORKSPACE = "nullif(current_setting('app.workspace_id', true), '')::uuid"
PROVIDERS = "provider IN ('openai', 'gemini', 'openrouter', 'compatible')"

# Parents first.
TENANT_TABLES = {
    "chat_settings": "SELECT, INSERT, UPDATE, DELETE",
    "conversations": "SELECT, INSERT, UPDATE, DELETE",
    "messages": "SELECT, INSERT, DELETE",
    "citations": "SELECT, INSERT, DELETE",
    "answer_reports": "SELECT, INSERT, DELETE",
    "usage_events": "SELECT, INSERT",
}


def _time(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, TIMESTAMPAware(timezone=True), nullable=nullable)


def _check(table: str, name: str, rule: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(rule, name=op.f(f"ck_{table}_{name}"))


def _child_of(table: str, parent: str, column: str) -> sa.ForeignKeyConstraint:
    """Includes the workspace, so a row cannot point at another workspace's parent."""
    return sa.ForeignKeyConstraint(
        [column, "workspace_id"],
        [f"{parent}.id", f"{parent}.workspace_id"],
        name=f"fk_{table}_{column}",
        ondelete="CASCADE",
    )


def _tenant_table(name: str, *parts) -> None:
    op.create_table(
        name,
        sa.Column("id", GUID, nullable=False),
        sa.Column("workspace_id", GUID, nullable=False),
        *parts,
        sa.PrimaryKeyConstraint("id", name=f"pk_{name}"),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.id"], name=f"fk_{name}_workspace_id", ondelete="CASCADE"
        ),
    )
    op.create_index(f"ix_{name}_workspace_id", name, ["workspace_id"])


def upgrade() -> None:
    op.add_column("memberships", sa.Column("daily_question_quota", sa.Integer))

    _tenant_table(
        "chat_settings",
        sa.Column("provider", sa.String(20)),
        sa.Column("model", sa.String(200)),
        sa.Column("paid_tier_confirmed", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("retention_days", sa.Integer, nullable=False, server_default="90"),
        sa.Column("daily_question_quota", sa.Integer, nullable=False, server_default="200"),
        sa.UniqueConstraint("workspace_id", name="uq_chat_settings_workspace_id"),
        _check("chat_settings", "provider", PROVIDERS),
        _check("chat_settings", "retention_days", "retention_days BETWEEN 1 AND 3650"),
        _check("chat_settings", "daily_question_quota", "daily_question_quota >= 0"),
    )

    _tenant_table(
        "conversations",
        sa.Column("user_id", GUID, nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        _time("created_at"),
        _time("updated_at"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_conversations_user_id", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("id", "workspace_id", name="uq_conversations_id_workspace_id"),
    )
    op.create_index(
        "ix_conversations_user_id_updated_at", "conversations", ["user_id", "updated_at"]
    )

    _tenant_table(
        "messages",
        sa.Column("conversation_id", GUID, nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("language", sa.String(10), nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("refusal", sa.String(40)),
        sa.Column("stopped", sa.Boolean, nullable=False, server_default=sa.false()),
        _time("created_at"),
        _child_of("messages", "conversations", "conversation_id"),
        sa.UniqueConstraint("id", "workspace_id", name="uq_messages_id_workspace_id"),
        _check("messages", "role", "role IN ('user', 'assistant')"),
        _check("messages", "source", "source IN ('text', 'voice')"),
    )
    op.create_index(
        "ix_messages_conversation_id_created_at", "messages", ["conversation_id", "created_at"]
    )
    op.create_index("ix_messages_created_at", "messages", ["created_at"])

    _tenant_table(
        "citations",
        sa.Column("message_id", GUID, nullable=False),
        sa.Column("marker", sa.Integer, nullable=False),
        sa.Column("chunk_id", GUID, nullable=False),
        sa.Column("document_id", GUID, nullable=False),
        sa.Column("version_id", GUID, nullable=False),
        sa.Column("page_start", sa.Integer, nullable=False),
        sa.Column("page_end", sa.Integer, nullable=False),
        _child_of("citations", "messages", "message_id"),
        sa.UniqueConstraint("message_id", "marker", name="uq_citations_message_id_marker"),
    )

    _tenant_table(
        "answer_reports",
        sa.Column("message_id", GUID, nullable=False),
        sa.Column("reporter_id", GUID, nullable=False),
        sa.Column("reason", sa.String(20), nullable=False),
        sa.Column("note", sa.String(500)),
        _time("created_at"),
        _child_of("answer_reports", "messages", "message_id"),
        sa.UniqueConstraint(
            "message_id", "reporter_id", name="uq_answer_reports_message_id_reporter_id"
        ),
        _check(
            "answer_reports",
            "reason",
            "reason IN ('wrong', 'not_supported', 'harmful', 'other')",
        ),
    )

    _tenant_table(
        "usage_events",
        sa.Column("user_id", GUID, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("quantity", sa.Integer, nullable=False),
        sa.Column("latency_ms", sa.Integer),
        sa.Column("provider", sa.String(20)),
        _time("created_at"),
    )
    op.create_index(
        "ix_usage_events_user_id_kind_created_at", "usage_events", ["user_id", "kind", "created_at"]
    )

    if op.get_bind().dialect.name == "postgresql":
        _secure_postgres()


def _secure_postgres() -> None:
    role = os.environ.get("VR_DB_APP_ROLE", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise RuntimeError("Set VR_DB_APP_ROLE to the app's restricted database role")
    for table, rights in TENANT_TABLES.items():
        op.execute(f"GRANT {rights} ON {table} TO {role}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant ON {table} USING (workspace_id = {WORKSPACE})"
            f" WITH CHECK (workspace_id = {WORKSPACE})"
        )


def downgrade() -> None:
    for table in reversed(TENANT_TABLES):
        op.drop_table(table)
    op.drop_column("memberships", "daily_question_quota")
