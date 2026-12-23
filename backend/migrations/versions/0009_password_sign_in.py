"""Sign-in with email and password only: drop everything two-step sign-in stored.

Going back down restores the empty columns and table. The secrets and recovery codes are gone for
good, so everyone would have to set two-step sign-in up again.
"""

import os
import re

import sqlalchemy as sa
from alembic import op
from fastapi_users_db_sqlalchemy.generics import GUID

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # On PostgreSQL the grants go with the table.
    op.drop_table("recovery_codes")
    op.drop_column("access_tokens", "mfa_verified")
    for column in ("totp_last_step", "totp_enabled", "totp_secret"):
        op.drop_column("users", column)


def downgrade() -> None:
    op.add_column("users", sa.Column("totp_secret", sa.String(255)))
    op.add_column(
        "users", sa.Column("totp_enabled", sa.Boolean, nullable=False, server_default=sa.false())
    )
    op.add_column("users", sa.Column("totp_last_step", sa.Integer))
    op.add_column(
        "access_tokens",
        sa.Column("mfa_verified", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "recovery_codes",
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("user_id", GUID, nullable=False),
        sa.PrimaryKeyConstraint("code_hash", name="pk_recovery_codes"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_recovery_codes_user_id", ondelete="CASCADE"
        ),
    )
    op.create_index("ix_recovery_codes_user_id", "recovery_codes", ["user_id"])
    if op.get_bind().dialect.name == "postgresql":
        role = os.environ.get("VR_DB_APP_ROLE", "")
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
            raise RuntimeError("Set VR_DB_APP_ROLE to the app's restricted database role")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON recovery_codes TO {role}")
