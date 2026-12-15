"""Add website_blog_categories and category/keyword-research audit columns for Blog Generation."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261215_0035"
down_revision = "20261215_0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "website_blog_categories",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("website_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("normalized_name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column(
            "source",
            sa.String(length=24),
            server_default="manual",
            nullable=False,
        ),
        sa.Column(
            "approval_status",
            sa.String(length=24),
            server_default="approved",
            nullable=False,
        ),
        sa.Column(
            "is_enabled",
            sa.Boolean(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("evidence_json", sa.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            name="fk_blog_category_website",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "website_id",
            "normalized_name",
            name="uq_blog_category_website_norm",
        ),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        "ix_blog_categories_site_state",
        "website_blog_categories",
        ["website_id", "approval_status", "is_enabled"],
    )

    op.add_column(
        "website_blog_weeks",
        sa.Column("planning_summary_json", sa.JSON(), nullable=True),
    )

    op.add_column(
        "website_blog_slots",
        sa.Column("category_id", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "website_blog_slots",
        sa.Column("category_name", sa.String(length=150), nullable=True),
    )
    op.add_column(
        "website_blog_slots",
        sa.Column("selection_reason", sa.Text(), nullable=True),
    )
    op.add_column(
        "website_blog_slots",
        sa.Column("research_audit_json", sa.JSON(), nullable=True),
    )
    op.create_foreign_key(
        "fk_blog_slot_category",
        "website_blog_slots",
        "website_blog_categories",
        ["category_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_blog_slot_category", "website_blog_slots", type_="foreignkey")
    op.drop_column("website_blog_slots", "research_audit_json")
    op.drop_column("website_blog_slots", "selection_reason")
    op.drop_column("website_blog_slots", "category_name")
    op.drop_column("website_blog_slots", "category_id")
    op.drop_column("website_blog_weeks", "planning_summary_json")
    op.drop_index("ix_blog_categories_site_state", table_name="website_blog_categories")
    op.drop_table("website_blog_categories")
