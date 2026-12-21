"""OCR approval and results, the Gemini paid-tier confirmation, one ledger entry per target.

No new tables: the columns join tenant tables that already have forced row-level security and
their grants. Table grants cover new columns, and the ledger's column grant still lets the app
role change only its progress columns.

On SQLite, `pages` is rebuilt to add its check. Nothing points at `pages`, so rebuilding it
removes no other rows.
"""

import sqlalchemy as sa
from alembic import op
from fastapi_users_db_sqlalchemy.generics import TIMESTAMPAware

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

OCR_RESULT = (
    "ocr_result IS NULL OR ocr_result IN ('high', 'medium', 'low', 'unreadable', 'declined')"
)


def upgrade() -> None:
    with op.batch_alter_table("pages") as batch:
        batch.add_column(sa.Column("ocr_result", sa.String(10)))
        batch.create_check_constraint(op.f("ck_pages_ocr_result"), OCR_RESULT)

    op.add_column("ingestion_jobs", sa.Column("ocr_month", sa.Date))
    op.add_column("ingestion_jobs", sa.Column("ocr_approved_at", TIMESTAMPAware(timezone=True)))
    op.add_column(
        "ingestion_jobs",
        sa.Column("attempts_at_approval", sa.Integer, nullable=False, server_default="0"),
    )
    op.add_column(
        "ocr_settings",
        sa.Column("paid_tier_confirmed", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    # A second request to delete the same thing adds nothing.
    op.create_index(
        "uq_deletion_ledger_target", "deletion_ledger", ["target_type", "target_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_deletion_ledger_target", table_name="deletion_ledger")
    op.drop_column("ocr_settings", "paid_tier_confirmed")
    op.drop_column("ingestion_jobs", "attempts_at_approval")
    op.drop_column("ingestion_jobs", "ocr_approved_at")
    op.drop_column("ingestion_jobs", "ocr_month")
    with op.batch_alter_table("pages") as batch:
        batch.drop_constraint(op.f("ck_pages_ocr_result"), type_="check")
        batch.drop_column("ocr_result")
