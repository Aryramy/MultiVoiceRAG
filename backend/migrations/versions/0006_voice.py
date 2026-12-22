"""Voice: the speech models a workspace chose, and answers whose playback ended early.

`voice_settings` is a tenant table with forced row-level security. No table holds audio.
"""

import os
import re

import sqlalchemy as sa
from alembic import op
from fastapi_users_db_sqlalchemy.generics import GUID

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

WORKSPACE = "nullif(current_setting('app.workspace_id', true), '')::uuid"
PROVIDERS = "IN ('openai', 'gemini', 'openrouter', 'compatible')"


def upgrade() -> None:
    op.create_table(
        "voice_settings",
        sa.Column("id", GUID, nullable=False),
        sa.Column("workspace_id", GUID, nullable=False),
        sa.Column("stt_provider", sa.String(20)),
        sa.Column("stt_model", sa.String(200)),
        sa.Column("tts_provider", sa.String(20)),
        sa.Column("tts_model", sa.String(200)),
        sa.Column("tts_voice", sa.String(200)),
        sa.Column("paid_tier_confirmed", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("id", name="pk_voice_settings"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_voice_settings_workspace_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("workspace_id", name="uq_voice_settings_workspace_id"),
        sa.CheckConstraint(
            f"stt_provider {PROVIDERS}", name=op.f("ck_voice_settings_stt_provider")
        ),
        sa.CheckConstraint(
            f"tts_provider {PROVIDERS}", name=op.f("ck_voice_settings_tts_provider")
        ),
    )
    op.create_index("ix_voice_settings_workspace_id", "voice_settings", ["workspace_id"])
    op.add_column(
        "messages", sa.Column("interrupted", sa.Boolean, nullable=False, server_default=sa.false())
    )
    if op.get_bind().dialect.name == "postgresql":
        _secure_postgres()


def _secure_postgres() -> None:
    role = os.environ.get("VR_DB_APP_ROLE", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise RuntimeError("Set VR_DB_APP_ROLE to the app's restricted database role")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON voice_settings TO {role}")
    op.execute("ALTER TABLE voice_settings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE voice_settings FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant ON voice_settings USING (workspace_id = {WORKSPACE})"
        f" WITH CHECK (workspace_id = {WORKSPACE})"
    )


def downgrade() -> None:
    op.drop_column("messages", "interrupted")
    op.drop_table("voice_settings")
