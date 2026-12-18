"""Retain legacy rules as immutable parents and create one schedule per kind."""

import sqlalchemy as sa
from alembic import op

revision = "20261216_0037"
down_revision = "20261216_0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("automation_rules", "automation_jobs"):
        op.alter_column(table, "website_id", existing_type=sa.BigInteger(), nullable=True)
    op.add_column("automation_rules", sa.Column("global_kind", sa.String(32)))
    op.add_column("automation_rules", sa.Column("review_reason", sa.Text()))
    op.create_unique_constraint("uq_automation_global_kind", "automation_rules", ["global_kind"])
    op.add_column("automation_jobs", sa.Column("prerequisite_ids", sa.JSON()))
    # The legacy Google poller also read times directly from websites. Include
    # these in the same review even when no Automation row was ever edited.
    op.execute("""
        INSERT INTO automation_rules
            (website_id, kind, enabled, frequency, timezone, time, weekdays,
             day_of_month, interval_minutes, priority, max_attempts, next_run_at, notes)
        SELECT w.id, 'google_submit', 1, 'daily', 'Asia/Manila',
               CONCAT(LPAD(w.google_index_submit_hour, 2, '0'), ':', LPAD(w.google_index_submit_minute, 2, '0')),
               JSON_ARRAY(), 1, 60, 50, 3,
               TIMESTAMP(DATE(UTC_TIMESTAMP() + INTERVAL 8 HOUR), MAKETIME(
                   w.google_index_submit_hour, w.google_index_submit_minute, 0)) - INTERVAL 8 HOUR
                   + INTERVAL IF(DATE(w.google_index_last_submitted_at + INTERVAL 8 HOUR) =
                       DATE(UTC_TIMESTAMP() + INTERVAL 8 HOUR), 1, 0) DAY,
               'Imported daily Google submission schedule'
        FROM websites w
        LEFT JOIN automation_rules r ON r.website_id = w.id AND r.kind = 'google_submit'
        WHERE w.google_index_auto_submit = 1 AND r.id IS NULL
    """)
    # Compare only fields relevant to the cadence. Keep every original setting,
    # next slot and job FK. Never dispatch the old website rows again.
    op.execute("""
        INSERT INTO automation_rules
            (global_kind, kind, enabled, frequency, timezone, time, weekdays,
             day_of_month, interval_minutes, priority, max_attempts, notes,
             next_run_at, review_reason)
        SELECT r.kind, r.kind, g.live AND g.variants = 1, r.frequency, r.timezone,
               r.time, r.weekdays, r.day_of_month, r.interval_minutes,
               CASE WHEN r.priority <> 50 THEN 101 - r.priority
                    WHEN r.kind IN ('scan','social_publish','article_publish','website_blog_publish') THEN 1
                    WHEN r.kind IN ('keywords','approval_prep') THEN 2
                    WHEN r.kind IN ('content_source_refresh','sports_schedule_sync') THEN 3
                    WHEN r.kind IN ('planned_keywords_generate','search_console','keyword_opportunities','content_gaps') THEN 4
                    WHEN r.kind = 'website_blog_prepare' THEN 5
                    WHEN r.kind = 'social_drafts' THEN 7
                    WHEN r.kind IN ('index_recheck','google_submit') THEN 8
                    WHEN r.kind LIKE 'backlink%' AND r.kind <> 'backlink_prepare' THEN 9
                    WHEN r.kind = 'daily_report' THEN 10 ELSE 6 END,
               r.max_attempts, r.notes, IF(g.variants = 1, g.next_due, NULL),
               IF(g.variants > 1, CONCAT('Review conflicting website schedules before enabling. ', g.options_text), NULL)
        FROM automation_rules r
        JOIN (
            SELECT kind, COALESCE(MIN(IF(enabled, id, NULL)), MIN(id)) AS representative,
                   MAX(enabled) AS live, MIN(IF(enabled, next_run_at, NULL)) AS next_due,
                   COUNT(DISTINCT cadence) AS variants,
                   GROUP_CONCAT(DISTINCT cadence ORDER BY cadence SEPARATOR ' / ') AS options_text
            FROM (
                SELECT id, kind, enabled, next_run_at,
                    CASE WHEN frequency = 'interval' THEN CONCAT('Every ', interval_minutes, ' minutes')
                         WHEN frequency = 'hourly' THEN CONCAT('Hourly at minute ', RIGHT(time, 2), ' ', timezone)
                         ELSE CONCAT_WS(' ', frequency, time, timezone,
                             IF(frequency IN ('weekly','specific_days'), CAST(weekdays AS CHAR), NULL),
                             IF(frequency = 'monthly', day_of_month, NULL)) END AS cadence
                FROM automation_rules WHERE website_id IS NOT NULL
            ) schedules GROUP BY kind
        ) g ON g.representative = r.id
    """)

    op.execute("""
        UPDATE automation_rules r JOIN websites w ON w.google_index_auto_submit = 1
        SET r.enabled = 0, r.next_run_at = NULL,
            r.review_reason = COALESCE(r.review_reason,
                'Review conflicting Google submission schedules imported from website settings.')
        WHERE r.global_kind = 'google_submit' AND
            (r.frequency <> 'daily' OR r.timezone <> 'Asia/Manila' OR
             r.time <> CONCAT(LPAD(w.google_index_submit_hour, 2, '0'), ':', LPAD(w.google_index_submit_minute, 2, '0')))
    """)
    # Retain the polling path for profiles with approved jobs or remote
    # schedules. An explicitly configured rule always takes precedence.
    op.execute("""
        INSERT INTO automation_rules
            (global_kind, kind, enabled, frequency, timezone, time, weekdays,
             day_of_month, interval_minutes, priority, max_attempts, next_run_at, notes)
        SELECT 'article_publish', 'article_publish', 1, 'interval', 'Asia/Manila',
               '00:00', JSON_ARRAY(), 1, 5, 1, 3, UTC_TIMESTAMP(),
               'Imported scheduled article publishing'
        FROM (SELECT 1 AS seed) s
        LEFT JOIN automation_rules r ON r.global_kind = 'article_publish'
        WHERE r.id IS NULL AND (
            EXISTS (SELECT 1 FROM article_publication_jobs j
                    JOIN article_publishing_profiles p ON j.profile_id = p.id
                    WHERE j.status = 'queued' AND p.platform IN ('telegraph', 'wordpress_com'))
            OR EXISTS (SELECT 1 FROM article_publication_records
                       WHERE platform = 'wordpress_com' AND status = 'scheduled')
            OR EXISTS (SELECT 1 FROM article_publishing_profiles
                       WHERE platform = 'telegraph' AND enabled = 1 AND auto_publish_enabled = 1)
        )
    """)


def downgrade() -> None:
    # Global jobs have no truthful website to assign. Never discard them.
    if op.get_bind().scalar(
        sa.text(
            "SELECT COUNT(*) FROM automation_jobs j JOIN automation_rules r ON j.rule_id=r.id "
            "WHERE r.global_kind IS NOT NULL OR j.website_id IS NULL"
        )
    ):
        raise RuntimeError("Global job history exists. Restore a pre-upgrade backup to roll back.")
    op.execute("DELETE FROM automation_rules WHERE global_kind IS NOT NULL")
    op.drop_column("automation_jobs", "prerequisite_ids")
    op.drop_constraint("uq_automation_global_kind", "automation_rules", type_="unique")
    op.drop_column("automation_rules", "review_reason")
    op.drop_column("automation_rules", "global_kind")
    for table in ("automation_rules", "automation_jobs"):
        op.alter_column(table, "website_id", existing_type=sa.BigInteger(), nullable=False)
