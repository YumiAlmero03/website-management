"""Add admin_notifications table and seed backlink_live_check automation rule.

Revision ID: 20261226_0043
Revises: 20261226_0042
Create Date: 2026-12-26 19:25:00.000000
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op

revision = "20261226_0043"
down_revision = "20261226_0042"
branch_labels = None
depends_on = None

MYSQL = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = None if op.get_context().as_sql else sa.inspect(bind)
    if inspector is None or not inspector.has_table("admin_notifications"):
        op.create_table(
            "admin_notifications",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column(
                "category",
                sa.String(64),
                nullable=False,
                server_default="backlink_monitor",
            ),
            sa.Column("notification_type", sa.String(64), nullable=False),
            sa.Column("severity", sa.String(16), nullable=False, server_default="warning"),
            sa.Column("status", sa.String(24), nullable=False, server_default="unread"),
            sa.Column("dedupe_key", sa.String(160), nullable=True),
            sa.Column(
                "website_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "websites.id",
                    name="fk_admin_notifications_website",
                    ondelete="CASCADE",
                ),
                nullable=True,
            ),
            sa.Column(
                "backlink_record_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "backlink_records.id",
                    name="fk_admin_notifications_backlink",
                    ondelete="SET NULL",
                ),
                nullable=True,
            ),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("referring_url", sa.String(2048), nullable=True),
            sa.Column("destination_url", sa.String(2048), nullable=True),
            sa.Column("http_status", sa.Integer(), nullable=True),
            sa.Column("verification_status", sa.String(32), nullable=True),
            sa.Column("action_url", sa.String(500), nullable=True),
            sa.Column("metadata_json", sa.JSON(), nullable=False),
            sa.Column(
                "occurrences",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("1"),
            ),
            sa.Column(
                "first_detected_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column(
                "last_detected_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column("read_at", sa.DateTime(), nullable=True),
            sa.Column("resolved_at", sa.DateTime(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
            ),
            **MYSQL,
        )
        op.create_index(
            "ix_admin_notifications_status_time",
            "admin_notifications",
            ["status", "last_detected_at"],
        )
        op.create_index(
            "ix_admin_notifications_website_status",
            "admin_notifications",
            ["website_id", "status"],
        )
        op.create_index(
            "ix_admin_notifications_dedupe_status",
            "admin_notifications",
            ["dedupe_key", "status"],
        )
        op.create_index(
            "ix_admin_notifications_backlink",
            "admin_notifications",
            ["backlink_record_id"],
        )

    # Seed the default daily backlink_live_check automation rule if not already configured.
    if inspector is not None and inspector.has_table("automation_rules"):
        exists = bind.execute(
            sa.text(
                "SELECT id FROM automation_rules WHERE global_kind = 'backlink_live_check' LIMIT 1"
            )
        ).scalar()
        if exists is None:
            now_utc = datetime.now(UTC)
            tz = ZoneInfo("Asia/Manila")
            local = now_utc.astimezone(tz)
            target_local = local.replace(hour=3, minute=0, second=0, microsecond=0)
            if target_local <= local:
                target_local = target_local + timedelta(days=1)
            next_run = target_local.astimezone(UTC).replace(tzinfo=None)
            bind.execute(
                sa.text(
                    """
                    INSERT INTO automation_rules (
                        website_id, kind, global_kind, enabled, frequency, timezone,
                        time, weekdays, day_of_month, interval_minutes, priority,
                        max_attempts, notes, next_run_at
                    ) VALUES (
                        NULL, 'backlink_live_check', 'backlink_live_check', 1, 'daily',
                        'Asia/Manila', '03:00', '[]', 1, 60, 45, 3,
                        'Checks all saved backlinks daily and logs Notifications for missing or broken links.',
                        :next_run
                    )
                    """
                ),
                {"next_run": next_run},
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = None if op.get_context().as_sql else sa.inspect(bind)
    if inspector is not None and inspector.has_table("automation_rules"):
        bind.execute(
            sa.text("DELETE FROM automation_rules WHERE global_kind = 'backlink_live_check'")
        )
    if inspector is None or inspector.has_table("admin_notifications"):
        op.drop_table("admin_notifications")
