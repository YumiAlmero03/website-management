"""Add the global banned words list and generated content review details."""

import sqlalchemy as sa
from alembic import op

revision = "20261207_0022"
down_revision = "20261207_0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "banned_words",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("phrase", sa.String(255), nullable=False),
        sa.Column("phrase_hash", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("phrase_hash", name="uq_banned_words_phrase_hash"),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index("ix_banned_words_enabled_id", "banned_words", ["enabled", "id"])
    op.add_column("editorial_articles", sa.Column("banned_word_violations_json", sa.JSON(), nullable=True))
    op.add_column("social_posts", sa.Column("banned_word_violations_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("social_posts", "banned_word_violations_json")
    op.drop_column("editorial_articles", "banned_word_violations_json")
    op.drop_table("banned_words")
