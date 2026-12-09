"""Allow deleting AI providers while preserving AI generation log history."""

import sqlalchemy as sa
from alembic import op

revision = "20261209_0024"
down_revision = "20261207_0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("fk_ai_logs_provider_id", "ai_generation_logs", type_="foreignkey")
    op.alter_column(
        "ai_generation_logs",
        "ai_provider_id",
        existing_type=sa.BigInteger(),
        nullable=True,
    )
    op.create_foreign_key(
        "fk_ai_logs_provider_id",
        "ai_generation_logs",
        "ai_providers",
        ["ai_provider_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_ai_logs_provider_id", "ai_generation_logs", type_="foreignkey")
    op.alter_column(
        "ai_generation_logs",
        "ai_provider_id",
        existing_type=sa.BigInteger(),
        nullable=False,
    )
    op.create_foreign_key(
        "fk_ai_logs_provider_id",
        "ai_generation_logs",
        "ai_providers",
        ["ai_provider_id"],
        ["id"],
        ondelete="RESTRICT",
    )
