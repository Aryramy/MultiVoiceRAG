"""Users, sessions, workspaces, memberships, invitations, audit log and row-level security."""

import os
import re

import sqlalchemy as sa
from alembic import op
from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

WORKSPACE = "nullif(current_setting('app.workspace_id', true), '')::uuid"
USER = "nullif(current_setting('app.user_id', true), '')::uuid"
OPERATOR = "current_setting('app.operator', true) = 'on'"

TENANT_TABLES = ("memberships", "invitations", "audit_logs")
GRANTS = {
    "users": "SELECT, INSERT, UPDATE, DELETE",
    "recovery_codes": "SELECT, INSERT, UPDATE, DELETE",
    "access_tokens": "SELECT, INSERT, UPDATE, DELETE",
    "sign_in_attempts": "SELECT, INSERT, UPDATE, DELETE",
    "workspaces": "SELECT, INSERT, UPDATE",
    "memberships": "SELECT, INSERT, UPDATE, DELETE",
    "invitations": "SELECT, INSERT, UPDATE, DELETE",
    "audit_logs": "SELECT, INSERT",
}


def _time(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, TIMESTAMPAware(timezone=True), nullable=nullable)


def _workspace_id() -> sa.Column:
    return sa.Column("workspace_id", GUID, nullable=False)


def _workspace_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["workspace_id"], ["workspaces.id"], name=f"fk_{table}_workspace_id", ondelete="CASCADE"
    )


def _user_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["user_id"], ["users.id"], name=f"fk_{table}_user_id", ondelete="CASCADE"
    )


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", GUID, nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("hashed_password", sa.String(1024), nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False),
        sa.Column("is_superuser", sa.Boolean, nullable=False),
        sa.Column("is_verified", sa.Boolean, nullable=False),
        sa.Column("totp_secret", sa.String(255)),
        sa.Column("totp_enabled", sa.Boolean, nullable=False),
        sa.Column("totp_last_step", sa.Integer),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "recovery_codes",
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("user_id", GUID, nullable=False),
        sa.PrimaryKeyConstraint("code_hash", name="pk_recovery_codes"),
        _user_fk("recovery_codes"),
    )
    op.create_index("ix_recovery_codes_user_id", "recovery_codes", ["user_id"])

    op.create_table(
        "access_tokens",
        sa.Column("token", sa.String(43), nullable=False),
        _time("created_at"),
        sa.Column("user_id", GUID, nullable=False),
        sa.Column("mfa_verified", sa.Boolean, nullable=False),
        sa.PrimaryKeyConstraint("token", name="pk_access_tokens"),
        _user_fk("access_tokens"),
    )
    op.create_index("ix_access_tokens_created_at", "access_tokens", ["created_at"])
    op.create_index("ix_access_tokens_user_id", "access_tokens", ["user_id"])

    op.create_table(
        "sign_in_attempts",
        sa.Column("id", GUID, nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        _time("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_sign_in_attempts"),
    )
    op.create_index(
        "ix_sign_in_attempts_key_hash_created_at", "sign_in_attempts", ["key_hash", "created_at"]
    )

    op.create_table(
        "workspaces",
        sa.Column("id", GUID, nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        _time("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_workspaces"),
    )

    role_check = "role IN ('admin', 'staff', 'client')"
    op.create_table(
        "memberships",
        sa.Column("id", GUID, nullable=False),
        _workspace_id(),
        sa.Column("user_id", GUID, nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        _time("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_memberships"),
        sa.UniqueConstraint("workspace_id", "user_id", name="uq_memberships_workspace_id_user_id"),
        sa.CheckConstraint(role_check, name="ck_memberships_role"),
        _workspace_fk("memberships"),
        _user_fk("memberships"),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])

    op.create_table(
        "invitations",
        sa.Column("id", GUID, nullable=False),
        _workspace_id(),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        _time("expires_at"),
        _time("accepted_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_invitations"),
        sa.UniqueConstraint("token_hash", name="uq_invitations_token_hash"),
        sa.CheckConstraint(role_check, name="ck_invitations_role"),
        _workspace_fk("invitations"),
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", GUID, nullable=False),
        _workspace_id(),
        sa.Column("actor_id", GUID),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("target_id", GUID),
        _time("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_audit_logs"),
        _workspace_fk("audit_logs"),
    )
    for table in TENANT_TABLES:
        op.create_index(f"ix_{table}_workspace_id", table, ["workspace_id"])

    if op.get_bind().dialect.name == "postgresql":
        _secure_postgres()


def _secure_postgres() -> None:
    role = os.environ.get("VR_DB_APP_ROLE", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise RuntimeError("Set VR_DB_APP_ROLE to the app's restricted database role")
    unsafe = op.get_bind().scalar(
        sa.text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = :role"),
        {"role": role},
    )
    if unsafe is None or unsafe:
        raise RuntimeError("The app role must exist, without superuser or BYPASSRLS")

    op.execute(f"GRANT USAGE ON SCHEMA public TO {role}")
    for table, rights in GRANTS.items():
        op.execute(f"GRANT {rights} ON {table} TO {role}")

    for table in (*TENANT_TABLES, "workspaces"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    for table in TENANT_TABLES:
        op.execute(
            f"CREATE POLICY tenant ON {table} USING (workspace_id = {WORKSPACE})"
            f" WITH CHECK (workspace_id = {WORKSPACE})"
        )
    op.execute(
        f"CREATE POLICY own_memberships ON memberships FOR SELECT"
        f" USING ({WORKSPACE} IS NULL AND user_id = {USER})"
    )
    op.execute(
        f"CREATE POLICY visible ON workspaces FOR SELECT USING (id = {WORKSPACE} OR {OPERATOR}"
        f" OR ({WORKSPACE} IS NULL AND id IN (SELECT workspace_id FROM memberships"
        f" WHERE user_id = {USER})))"
    )
    op.execute(f"CREATE POLICY operator_adds ON workspaces FOR INSERT WITH CHECK ({OPERATOR})")
    op.execute(
        f"CREATE POLICY operator_changes ON workspaces FOR UPDATE USING ({OPERATOR})"
        f" WITH CHECK ({OPERATOR})"
    )


def downgrade() -> None:
    for table in reversed(GRANTS):
        op.drop_table(table)
