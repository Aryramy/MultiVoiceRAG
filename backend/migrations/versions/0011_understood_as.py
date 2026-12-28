"""An answer keeps the complete question it was made from, when a follow-up question was
rewritten. Empty for every other message. The table's grants and row-level security stay."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("understood_as", sa.Text))


def downgrade() -> None:
    op.drop_column("messages", "understood_as")
