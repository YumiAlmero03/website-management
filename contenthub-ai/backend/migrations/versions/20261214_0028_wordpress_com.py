"""Add WordPress.com OAuth state and publication history fields."""

import sqlalchemy as sa
from alembic import op

revision = "20261214_0028"
down_revision = "20261214_0027"
branch_labels = None
depends_on = None


MYSQL_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}


def upgrade() -> None:
    op.create_table(
        "wordpress_oauth_states",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("state_hash", sa.String(64), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("medium_id", sa.BigInteger(), nullable=False),
        sa.Column("website_id", sa.BigInteger(), nullable=False),
        sa.Column("site_url", sa.String(2048), nullable=False),
        sa.Column("requested_scopes", sa.String(255), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("consumed_at", sa.DateTime()),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_wp_oauth_state_user", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["medium_id"], ["mediums.id"], name="fk_wp_oauth_state_medium", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["website_id"], ["websites.id"], name="fk_wp_oauth_state_website", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("state_hash", name="uq_wordpress_oauth_state_hash"),
        **MYSQL_OPTIONS,
    )
    op.create_index(
        "ix_wordpress_oauth_states_expiry",
        "wordpress_oauth_states",
        ["status", "expires_at"],
    )
    op.add_column(
        "article_publication_records",
        sa.Column("wordpress_site_id", sa.String(64), nullable=True),
    )
    op.add_column(
        "article_publication_records",
        sa.Column("publication_type", sa.String(24), nullable=True),
    )
    op.add_column(
        "article_publication_records",
        sa.Column("scheduled_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "article_publication_records",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "article_publication_records",
        sa.Column("error_message", sa.String(500), nullable=True),
    )
    op.execute(
        """
        INSERT IGNORE INTO medium_platforms (category, `key`, name, is_active)
        VALUES ('editorial', 'wordpress_com', 'WordPress.com', 1)
        """
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM medium_platforms WHERE category='editorial' AND `key`='wordpress_com'"
    )
    op.drop_column("article_publication_records", "error_message")
    op.drop_column("article_publication_records", "retry_count")
    op.drop_column("article_publication_records", "scheduled_at")
    op.drop_column("article_publication_records", "publication_type")
    op.drop_column("article_publication_records", "wordpress_site_id")
    op.drop_index("ix_wordpress_oauth_states_expiry", table_name="wordpress_oauth_states")
    op.drop_table("wordpress_oauth_states")
