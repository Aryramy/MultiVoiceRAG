"""Lean admin: one preset per workspace, page and member limits, and reviewed reports.

`presets` is a tenant table with forced row-level security. On `answer_reports` the app role may
change only the two review columns, so a report itself stays as it was sent.
"""

import os
import re

import sqlalchemy as sa
from alembic import op
from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

WORKSPACE = "nullif(current_setting('app.workspace_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "presets",
        sa.Column("id", GUID, nullable=False),
        sa.Column("workspace_id", GUID, nullable=False),
        sa.Column("name_en", sa.String(60)),
        sa.Column("name_ar", sa.String(60)),
        sa.Column("welcome_en", sa.String(300)),
        sa.Column("welcome_ar", sa.String(300)),
        sa.Column("disclaimer_en", sa.String(500)),
        sa.Column("disclaimer_ar", sa.String(500)),
        sa.Column("starters_en", sa.JSON, nullable=False),
        sa.Column("starters_ar", sa.JSON, nullable=False),
        sa.Column("strict", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("id", name="pk_presets"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_presets_workspace_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("workspace_id", name="uq_presets_workspace_id"),
    )
    op.create_index("ix_presets_workspace_id", "presets", ["workspace_id"])
    op.add_column(
        "workspaces", sa.Column("page_limit", sa.Integer, nullable=False, server_default="10000")
    )
    op.add_column(
        "workspaces", sa.Column("member_limit", sa.Integer, nullable=False, server_default="20")
    )
    op.add_column("answer_reports", sa.Column("reviewed_at", TIMESTAMPAware(timezone=True)))
    op.add_column("answer_reports", sa.Column("reviewed_by", GUID))
    for table in ("audit_logs", "usage_events"):
        op.create_index(
            f"ix_{table}_workspace_id_created_at", table, ["workspace_id", "created_at"]
        )
    if op.get_bind().dialect.name == "postgresql":
        _secure_postgres()


def _secure_postgres() -> None:
    role = os.environ.get("VR_DB_APP_ROLE", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise RuntimeError("Set VR_DB_APP_ROLE to the app's restricted database role")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON presets TO {role}")
    op.execute("ALTER TABLE presets ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE presets FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant ON presets USING (workspace_id = {WORKSPACE})"
        f" WITH CHECK (workspace_id = {WORKSPACE})"
    )
    op.execute(f"GRANT UPDATE (reviewed_at, reviewed_by) ON answer_reports TO {role}")


def downgrade() -> None:
    for table in ("usage_events", "audit_logs"):
        op.drop_index(f"ix_{table}_workspace_id_created_at", table_name=table)
    # On PostgreSQL the column grants go with their columns.
    op.drop_column("answer_reports", "reviewed_by")
    op.drop_column("answer_reports", "reviewed_at")
    op.drop_column("workspaces", "member_limit")
    op.drop_column("workspaces", "page_limit")
    op.drop_table("presets")
