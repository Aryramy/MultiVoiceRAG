"""Documents, versions, pages, chunks, jobs, OCR, embedding spaces and the deletion ledger."""

import os
import re

import sqlalchemy as sa
from alembic import op
from fastapi_users_db_sqlalchemy.generics import GUID, TIMESTAMPAware

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

WORKSPACE = "nullif(current_setting('app.workspace_id', true), '')::uuid"
PROVIDERS = "provider IN ('openai', 'gemini', 'openrouter', 'compatible')"

ALL = "SELECT, INSERT, UPDATE, DELETE"
# Parents first.
TENANT_TABLES = {
    "documents": ALL,
    "document_versions": ALL,
    "pages": ALL,
    "chunks": ALL,
    "ingestion_jobs": ALL,
    "ocr_cache": ALL,
    "ocr_usage": ALL,
    "ocr_settings": ALL,
    # What to delete can never be changed or removed, only how far it got.
    "deletion_ledger": (
        "SELECT, INSERT, UPDATE (attempts, last_error, next_retry_at, completed_at)"
    ),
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
    op.add_column(
        "workspaces",
        sa.Column("strict_local_only", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "workspaces",
        sa.Column("ocr_pages_per_month", sa.Integer, nullable=False, server_default="2000"),
    )

    op.create_table(
        "embedding_spaces",
        sa.Column("id", GUID, nullable=False),
        sa.Column("embedding_provider", sa.String(40), nullable=False),
        sa.Column("embedding_model", sa.String(200), nullable=False),
        sa.Column("embedding_dim", sa.Integer, nullable=False),
        sa.Column("collection_version", sa.Integer, nullable=False),
        _time("created_at"),
        sa.PrimaryKeyConstraint("id", name="pk_embedding_spaces"),
        sa.UniqueConstraint(
            "embedding_provider",
            "embedding_model",
            "embedding_dim",
            "collection_version",
            name="uq_embedding_spaces_space",
        ),
        _check("embedding_spaces", "embedding_dim", "embedding_dim > 0"),
    )

    _tenant_table(
        "documents",
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("visibility", sa.String(10), nullable=False),
        sa.Column("created_by", GUID),
        _time("created_at"),
        _time("deleted_at", nullable=True),
        sa.UniqueConstraint("id", "workspace_id", name="uq_documents_id_workspace_id"),
        _check("documents", "visibility", "visibility IN ('public', 'internal', 'admin_only')"),
    )

    _tenant_table(
        "document_versions",
        sa.Column("document_id", GUID, nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        _time("upload_expires_at"),
        sa.Column("file_sha256", sa.String(64)),
        sa.Column("size_bytes", sa.Integer),
        sa.Column("storage_key", sa.String(80)),
        sa.Column("page_count", sa.Integer),
        sa.Column("language", sa.String(10)),
        sa.Column("error_code", sa.String(40)),
        sa.Column("embedding_space_id", GUID),
        sa.Column("created_by", GUID),
        _time("created_at"),
        _time("published_at", nullable=True),
        _child_of("document_versions", "documents", "document_id"),
        sa.ForeignKeyConstraint(
            ["embedding_space_id"],
            ["embedding_spaces.id"],
            name="fk_document_versions_embedding_space_id",
        ),
        sa.UniqueConstraint("id", "workspace_id", name="uq_document_versions_id_workspace_id"),
        _check(
            "document_versions",
            "state",
            "state IN ('awaiting_upload', 'receiving', 'expired', 'rejected', 'queued',"
            " 'processing', 'awaiting_ocr', 'failed', 'searchable', 'superseded')",
        ),
        _check("document_versions", "kind", "kind IN ('pdf', 'docx', 'txt', 'md')"),
        _check(
            "document_versions",
            "searchable",
            "state <> 'searchable' OR (embedding_space_id IS NOT NULL"
            " AND published_at IS NOT NULL)",
        ),
    )
    op.create_index("ix_document_versions_document_id", "document_versions", ["document_id"])
    op.create_index(
        "uq_document_versions_searchable",
        "document_versions",
        ["document_id"],
        unique=True,
        sqlite_where=sa.text("state = 'searchable'"),
        postgresql_where=sa.text("state = 'searchable'"),
    )

    _tenant_table(
        "pages",
        sa.Column("version_id", GUID, nullable=False),
        sa.Column("page_number", sa.Integer, nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("quality", sa.String(20)),
        sa.Column("content_hash", sa.String(64), nullable=False),
        _child_of("pages", "document_versions", "version_id"),
        sa.UniqueConstraint("version_id", "page_number", name="uq_pages_version_id_page_number"),
        _check("pages", "source", "source IN ('text', 'ocr', 'skipped')"),
    )

    _tenant_table(
        "chunks",
        sa.Column("version_id", GUID, nullable=False),
        sa.Column("page_start", sa.Integer, nullable=False),
        sa.Column("page_end", sa.Integer, nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("normalised_text", sa.Text, nullable=False),
        sa.Column("vector_id", GUID, nullable=False),
        _child_of("chunks", "document_versions", "version_id"),
        sa.UniqueConstraint(
            "version_id", "page_start", "ordinal", name="uq_chunks_version_id_page_start_ordinal"
        ),
        sa.UniqueConstraint("vector_id", name="uq_chunks_vector_id"),
    )

    _tenant_table(
        "ingestion_jobs",
        sa.Column("version_id", GUID, nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("next_page", sa.Integer, nullable=False),
        sa.Column("total_pages", sa.Integer),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("lease_token", GUID),
        _time("lease_expires_at", nullable=True),
        sa.Column("ocr_pages_reserved", sa.Integer, nullable=False),
        sa.Column("error_code", sa.String(40)),
        _time("created_at"),
        _child_of("ingestion_jobs", "document_versions", "version_id"),
        sa.UniqueConstraint("version_id", name="uq_ingestion_jobs_version_id"),
        _check(
            "ingestion_jobs",
            "state",
            "state IN ('queued', 'running', 'paused', 'done', 'failed')",
        ),
        _check(
            "ingestion_jobs",
            "lease",
            "(state = 'running') = (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
        ),
    )

    _tenant_table(
        "ocr_cache",
        sa.Column("file_sha256", sa.String(64), nullable=False),
        sa.Column("page_number", sa.Integer, nullable=False),
        sa.Column("ocr_provider", sa.String(20), nullable=False),
        sa.Column("ocr_model_version", sa.String(200), nullable=False),
        sa.Column("prompt_version", sa.String(20), nullable=False),
        sa.Column("result", sa.JSON, nullable=False),
        _time("created_at"),
        sa.UniqueConstraint(
            "workspace_id",
            "file_sha256",
            "page_number",
            "ocr_provider",
            "ocr_model_version",
            "prompt_version",
            name="uq_ocr_cache_key",
        ),
    )

    _tenant_table(
        "ocr_usage",
        sa.Column("month", sa.Date, nullable=False),
        sa.Column("pages_reserved", sa.Integer, nullable=False),
        sa.Column("pages_used", sa.Integer, nullable=False),
        sa.UniqueConstraint("workspace_id", "month", name="uq_ocr_usage_workspace_id_month"),
        _check("ocr_usage", "pages", "pages_reserved >= 0 AND pages_used >= 0"),
    )

    _tenant_table(
        "ocr_settings",
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.UniqueConstraint("workspace_id", name="uq_ocr_settings_workspace_id"),
        _check("ocr_settings", "provider", PROVIDERS),
    )

    _tenant_table(
        "deletion_ledger",
        sa.Column("target_type", sa.String(10), nullable=False),
        sa.Column("target_id", GUID, nullable=False),
        sa.Column("storage_key", sa.String(80)),
        sa.Column("file_sha256", sa.String(64)),
        sa.Column("requested_by", GUID),
        _time("requested_at"),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("last_error", sa.String(40)),
        _time("next_retry_at", nullable=True),
        _time("completed_at", nullable=True),
        _check("deletion_ledger", "target_type", "target_type IN ('document', 'version')"),
        _check("deletion_ledger", "attempts", "attempts >= 0"),
    )

    if op.get_bind().dialect.name == "postgresql":
        _secure_postgres()


def _secure_postgres() -> None:
    role = os.environ.get("VR_DB_APP_ROLE", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise RuntimeError("Set VR_DB_APP_ROLE to the app's restricted database role")
    op.execute(f"GRANT SELECT, INSERT ON embedding_spaces TO {role}")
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
    op.drop_table("embedding_spaces")
    op.drop_column("workspaces", "ocr_pages_per_month")
    op.drop_column("workspaces", "strict_local_only")
