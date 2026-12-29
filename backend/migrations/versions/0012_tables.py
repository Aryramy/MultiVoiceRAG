"""Excel and CSV files: two more kinds of file, and what the sheets of one hold.

No new table: the column joins a tenant table that already has forced row-level security and its
grants. The rows of a spreadsheet are not here but in a file of their own (app.adapters.files).

On SQLite, `document_versions` is rebuilt to change its check. Migrations run with foreign keys
switched off there, so the rows that point at it stay. Not every version of Alembic and SQLAlchemy
copies the checks of a table, so they are taken off and named again.
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

TABLE = "document_versions"
KIND = "ck_document_versions_kind"
OLD = "kind IN ('pdf', 'docx', 'txt', 'md')"
NEW = "kind IN ('pdf', 'docx', 'txt', 'md', 'xlsx', 'csv')"
OTHERS = {
    "ck_document_versions_state": (
        "state IN ('awaiting_upload', 'receiving', 'expired', 'rejected', 'queued', 'processing',"
        " 'awaiting_ocr', 'failed', 'searchable', 'superseded')"
    ),
    "ck_document_versions_searchable": (
        "state <> 'searchable' OR (embedding_space_id IS NOT NULL AND published_at IS NOT NULL)"
    ),
}


def _kinds(allowed: str) -> None:
    if op.get_bind().dialect.name == "sqlite":
        table = sa.Table(TABLE, sa.MetaData(), autoload_with=op.get_bind())
        for check in [c for c in table.constraints if isinstance(c, sa.CheckConstraint)]:
            table.constraints.remove(check)
        for name, rule in {KIND: allowed, **OTHERS}.items():
            table.append_constraint(sa.CheckConstraint(rule, name=op.f(name)))
        with op.batch_alter_table(TABLE, copy_from=table, recreate="always"):
            pass
    else:
        op.drop_constraint(op.f(KIND), TABLE, type_="check")
        op.create_check_constraint(op.f(KIND), TABLE, allowed)


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("tables", sa.JSON))
    _kinds(NEW)


def downgrade() -> None:
    # The older app knows no spreadsheets. Their text stays searchable. Row-level security would
    # hide the rows from their owner too.
    postgres = op.get_bind().dialect.name == "postgresql"
    if postgres:
        op.execute(f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"UPDATE {TABLE} SET kind = 'txt' WHERE kind IN ('xlsx', 'csv')")
    if postgres:
        op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    _kinds(OLD)
    op.drop_column(TABLE, "tables")
