"""Add admin_tasks table for manual, system-synced, and assistant-editable operational tasks."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261214_0032"
down_revision = "20261214_0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_tasks",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column("priority", sa.String(length=16), server_default="normal", nullable=False),
        sa.Column("category", sa.String(length=40), server_default="general", nullable=False),
        sa.Column("source", sa.String(length=24), server_default="manual", nullable=False),
        sa.Column(
            "created_by_label", sa.String(length=64), server_default="admin", nullable=False
        ),
        sa.Column("updated_by_label", sa.String(length=64), nullable=True),
        sa.Column("website_id", sa.BigInteger(), nullable=True),
        sa.Column("action_url", sa.String(length=500), nullable=True),
        sa.Column("dedupe_key", sa.String(length=191), nullable=True),
        sa.Column(
            "user_modified", sa.Boolean(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("due_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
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
            name="fk_admin_tasks_website_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedupe_key", name="uq_admin_tasks_dedupe_key"),
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
        mysql_engine="InnoDB",
    )
    op.create_index(
        "ix_admin_tasks_status_priority",
        "admin_tasks",
        ["status", "priority", "due_at", "id"],
    )
    op.create_index("ix_admin_tasks_website_status", "admin_tasks", ["website_id", "status"])
    op.create_index("ix_admin_tasks_source_status", "admin_tasks", ["source", "status"])


def downgrade() -> None:
    op.drop_index("ix_admin_tasks_source_status", table_name="admin_tasks")
    op.drop_index("ix_admin_tasks_website_status", table_name="admin_tasks")
    op.drop_index("ix_admin_tasks_status_priority", table_name="admin_tasks")
    op.drop_table("admin_tasks")
