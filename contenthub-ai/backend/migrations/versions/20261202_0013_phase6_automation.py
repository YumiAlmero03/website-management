"""Add the persistent Phase 6 automation queue and execution history."""

import sqlalchemy as sa
from alembic import op

revision = "20261202_0013"
down_revision = "20261128_0012"
branch_labels = None
depends_on = None

MYSQL = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )


def upgrade() -> None:
    control = op.create_table(
        "automation_controls",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("scheduler_checked_at", sa.DateTime()),
        sa.Column("worker_checked_at", sa.DateTime()),
        *_timestamps(),
        **MYSQL,
    )
    op.bulk_insert(control, [{"id": 1, "paused": False}])
    op.create_table(
        "automation_rules",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("website_id", sa.BigInteger(), sa.ForeignKey("websites.id", name="fk_automation_rule_website", ondelete="RESTRICT"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("frequency", sa.String(24), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("time", sa.String(5), nullable=False),
        sa.Column("weekdays", sa.JSON(), nullable=False),
        sa.Column("day_of_month", sa.Integer(), nullable=False),
        sa.Column("interval_minutes", sa.Integer(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime()),
        *_timestamps(),
        sa.UniqueConstraint("website_id", "kind", name="uq_automation_rule_website_kind"),
        **MYSQL,
    )
    op.create_index("ix_automation_rules_due", "automation_rules", ["enabled", "next_run_at", "id"])
    op.create_table(
        "automation_jobs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("rule_id", sa.BigInteger(), sa.ForeignKey("automation_rules.id", name="fk_automation_job_rule", ondelete="RESTRICT"), nullable=False),
        sa.Column("website_id", sa.BigInteger(), sa.ForeignKey("websites.id", name="fk_automation_job_website", ondelete="RESTRICT"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("active_key", sa.String(96)),
        sa.Column("worker_id", sa.String(96)),
        sa.Column("claim_token", sa.String(36)),
        sa.Column("scheduled_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime()),
        sa.Column("finished_at", sa.DateTime()),
        sa.Column("heartbeat_at", sa.DateTime()),
        sa.Column("lease_expires_at", sa.DateTime()),
        sa.Column("dry_run", sa.Boolean(), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("result", sa.JSON()),
        sa.Column("error", sa.String(1024)),
        sa.Column("error_code", sa.String(64)),
        sa.Column("dependency_reason", sa.String(1024)),
        *_timestamps(),
        sa.UniqueConstraint("idempotency_key", name="uq_automation_job_idempotency"),
        sa.UniqueConstraint("active_key", name="uq_automation_job_active"),
        **MYSQL,
    )
    for name, columns in {
        "claim": ["status", "scheduled_at", "priority", "id"],
        "lease": ["status", "lease_expires_at"],
        "rule": ["rule_id", "id"],
        "site_time": ["website_id", "created_at"],
    }.items():
        op.create_index(f"ix_automation_jobs_{name}", "automation_jobs", columns)
    op.create_table(
        "automation_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("job_id", sa.BigInteger(), sa.ForeignKey("automation_jobs.id", name="fk_automation_event_job", ondelete="SET NULL")),
        sa.Column("website_id", sa.BigInteger(), sa.ForeignKey("websites.id", name="fk_automation_event_website", ondelete="SET NULL")),
        sa.Column("kind", sa.String(32)),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("detail", sa.String(1024)),
        sa.Column("actor", sa.String(96)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        **MYSQL,
    )
    op.create_index("ix_automation_events_time", "automation_events", ["created_at", "status"])
    op.create_index("ix_automation_events_site_time", "automation_events", ["website_id", "created_at"])


def downgrade() -> None:
    for name in ("automation_events", "automation_jobs", "automation_rules", "automation_controls"):
        op.drop_table(name)
