"""Customers' provider keys, and the providers each workspace may use."""

import os
import re

import sqlalchemy as sa
from alembic import op
from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

WORKSPACE = "nullif(current_setting('app.workspace_id', true), '')::uuid"


def _time(name: str) -> sa.Column:
    return sa.Column(name, TIMESTAMPAware(timezone=True), nullable=False)


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("allowed_providers", sa.JSON(none_as_null=True)))
    op.create_table(
        "provider_keys",
        sa.Column("id", GUID, nullable=False),
        sa.Column("workspace_id", GUID, nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("endpoint", sa.String(500)),
        sa.Column("secret", sa.Text, nullable=False),
        sa.Column("key_version", sa.Integer, nullable=False),
        sa.Column("hint", sa.String(4), nullable=False),
        sa.Column("models", sa.JSON, nullable=False),
        sa.Column("voices", sa.JSON, nullable=False),
        _time("checked_at"),
        sa.Column("check_error", sa.String(40)),
        _time("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_provider_keys"),
        sa.UniqueConstraint(
            "workspace_id", "provider", name="uq_provider_keys_workspace_id_provider"
        ),
        sa.CheckConstraint(
            "provider IN ('openai', 'gemini', 'openrouter', 'compatible')",
            name="ck_provider_keys_provider",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_provider_keys_workspace_id",
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_provider_keys_workspace_id", "provider_keys", ["workspace_id"])

    if op.get_bind().dialect.name == "postgresql":
        _secure_postgres()


def _secure_postgres() -> None:
    role = os.environ.get("VR_DB_APP_ROLE", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise RuntimeError("Set VR_DB_APP_ROLE to the app's restricted database role")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON provider_keys TO {role}")
    op.execute("ALTER TABLE provider_keys ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE provider_keys FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant ON provider_keys USING (workspace_id = {WORKSPACE})"
        f" WITH CHECK (workspace_id = {WORKSPACE})"
    )


def downgrade() -> None:
    op.drop_table("provider_keys")
    op.drop_column("workspaces", "allowed_providers")
