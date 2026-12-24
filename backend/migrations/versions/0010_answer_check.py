"""An admin may choose a language model that checks written answers. Empty, as after this
migration: the local check, as before."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_settings", sa.Column("check_provider", sa.String(20)))
    op.add_column("chat_settings", sa.Column("check_model", sa.String(200)))
    op.add_column(
        "chat_settings",
        sa.Column(
            "check_paid_tier_confirmed", sa.Boolean, nullable=False, server_default=sa.false()
        ),
    )


def downgrade() -> None:
    for column in ("check_paid_tier_confirmed", "check_model", "check_provider"):
        op.drop_column("chat_settings", column)
