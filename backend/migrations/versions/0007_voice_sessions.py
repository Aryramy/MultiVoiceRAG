"""Open voice sessions: one member, one room, one worker.

A row exists only while the session is open. `voice_sessions` is a tenant table with forced
row-level security. It holds a hash of the worker's token, and no audio or words.
"""

import os
import re

import sqlalchemy as sa
from alembic import op
from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

WORKSPACE = "nullif(current_setting('app.workspace_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "voice_sessions",
        sa.Column("id", GUID, nullable=False),
        sa.Column("workspace_id", GUID, nullable=False),
        sa.Column("user_id", GUID, nullable=False),
        sa.Column("conversation_id", GUID),
        sa.Column("language", sa.String(10), nullable=False),
        sa.Column("token_hash", sa.String(64)),
        sa.Column("expires_at", TIMESTAMPAware(timezone=True), nullable=False),
        sa.Column("ends_at", TIMESTAMPAware(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_voice_sessions"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_voice_sessions_workspace_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_voice_sessions_user_id", ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "workspace_id", "user_id", name="uq_voice_sessions_workspace_id_user_id"
        ),
    )
    op.create_index("ix_voice_sessions_workspace_id", "voice_sessions", ["workspace_id"])
    if op.get_bind().dialect.name == "postgresql":
        _secure_postgres()


def _secure_postgres() -> None:
    role = os.environ.get("VR_DB_APP_ROLE", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise RuntimeError("Set VR_DB_APP_ROLE to the app's restricted database role")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON voice_sessions TO {role}")
    op.execute("ALTER TABLE voice_sessions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE voice_sessions FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant ON voice_sessions USING (workspace_id = {WORKSPACE})"
        f" WITH CHECK (workspace_id = {WORKSPACE})"
    )


def downgrade() -> None:
    op.drop_table("voice_sessions")
