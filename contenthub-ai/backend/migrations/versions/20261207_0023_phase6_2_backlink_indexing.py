"""Add Phase 6.2 Backlink Indexing Manager tables."""

import sqlalchemy as sa
from alembic import op

revision = "20261207_0023"
down_revision = "20261207_0022"
branch_labels = None
depends_on = None

MYSQL = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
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
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )


def upgrade() -> None:
    op.create_table(
        "indexing_provider_configurations",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("provider_type", sa.String(32), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("hostname", sa.String(255), nullable=True),
        sa.Column("indexnow_key", sa.String(128), nullable=True),
        sa.Column("key_location", sa.String(1000), nullable=True),
        sa.Column("api_endpoint", sa.String(500), nullable=True),
        sa.Column(
            "host_verification_status",
            sa.String(32),
            nullable=False,
            server_default="unverified",
        ),
        sa.Column("auth_mode", sa.String(32), nullable=True),
        sa.Column(
            "source_website_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "websites.id", name="fk_idx_provider_source_site", ondelete="SET NULL"
            ),
            nullable=True,
        ),
        sa.Column("encrypted_credentials_json", sa.Text(), nullable=True),
        sa.Column("account_label", sa.String(255), nullable=True),
        sa.Column("property_url", sa.String(500), nullable=True),
        sa.Column("property_type", sa.String(24), nullable=True),
        sa.Column("available_properties_json", sa.JSON(), nullable=False),
        sa.Column(
            "connection_status",
            sa.String(32),
            nullable=False,
            server_default="not_tested",
        ),
        sa.Column(
            "is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")
        ),
        sa.Column("last_verified_at", sa.DateTime(), nullable=True),
        sa.Column("last_verification_message", sa.String(500), nullable=True),
        *_timestamps(),
        **MYSQL,
    )
    op.create_index(
        "ix_idx_provider_type_enabled",
        "indexing_provider_configurations",
        ["provider_type", "is_enabled"],
    )
    op.create_index("ix_idx_provider_hostname", "indexing_provider_configurations", ["hostname"])
    op.create_index(
        "ix_idx_provider_source_site",
        "indexing_provider_configurations",
        ["source_website_id"],
    )

    op.create_table(
        "indexing_host_verifications",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "provider_config_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "indexing_provider_configurations.id",
                name="fk_idx_host_verif_config",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("hostname", sa.String(255), nullable=False),
        sa.Column("verification_method", sa.String(32), nullable=False),
        sa.Column("key_location", sa.String(1000), nullable=True),
        sa.Column("expected_key", sa.String(128), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("response_excerpt", sa.String(500), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column("checked_at", sa.DateTime(), nullable=False),
        *_timestamps(),
        **MYSQL,
    )
    op.create_index(
        "ix_idx_host_verif_config_time",
        "indexing_host_verifications",
        ["provider_config_id", "checked_at"],
    )
    op.create_index(
        "ix_idx_host_verif_host",
        "indexing_host_verifications",
        ["hostname", "checked_at"],
    )

    op.create_table(
        "backlink_records",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "root_website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_backlink_rec_website", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("backlink_tier", sa.String(16), nullable=False, server_default="tier_1"),
        sa.Column(
            "medium_id",
            sa.BigInteger(),
            sa.ForeignKey("mediums.id", name="fk_backlink_rec_medium", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "parent_backlink_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "backlink_records.id", name="fk_backlink_rec_parent", ondelete="SET NULL"
            ),
            nullable=True,
        ),
        sa.Column("referring_url", sa.Text(), nullable=False),
        sa.Column("referring_url_hash", sa.String(64), nullable=False),
        sa.Column("referring_host", sa.String(255), nullable=False),
        sa.Column("destination_url", sa.Text(), nullable=True),
        sa.Column(
            "target_content_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "website_contents.id",
                name="fk_backlink_rec_target_content",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("anchor_text", sa.String(255), nullable=True),
        sa.Column("link_rel", sa.String(100), nullable=True),
        sa.Column("platform_key", sa.String(64), nullable=False, server_default="custom"),
        sa.Column("medium_account_name", sa.String(160), nullable=True),
        sa.Column("source_kind", sa.String(32), nullable=False, server_default="manual"),
        sa.Column(
            "article_publication_record_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "article_publication_records.id",
                name="fk_backlink_rec_art_pub",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column(
            "publication_record_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "publication_records.id", name="fk_backlink_rec_pub", ondelete="SET NULL"
            ),
            nullable=True,
        ),
        sa.Column(
            "social_post_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "social_posts.id", name="fk_backlink_rec_social_post", ondelete="SET NULL"
            ),
            nullable=True,
        ),
        sa.Column(
            "medium_reservation_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "medium_publication_reservations.id",
                name="fk_backlink_rec_reservation",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("publication_history_json", sa.JSON(), nullable=False),
        sa.Column(
            "backlink_verification_status",
            sa.String(32),
            nullable=False,
            server_default="not_checked",
        ),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("http_accessible", sa.Boolean(), nullable=True),
        sa.Column(
            "google_index_status",
            sa.String(32),
            nullable=False,
            server_default="not_checked",
        ),
        sa.Column(
            "google_request_status",
            sa.String(32),
            nullable=False,
            server_default="not_requested",
        ),
        sa.Column(
            "indexnow_status",
            sa.String(32),
            nullable=False,
            server_default="not_configured",
        ),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_submitted_at", sa.DateTime(), nullable=True),
        sa.Column("next_scheduled_check_at", sa.DateTime(), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint(
            "root_website_id", "referring_url_hash", name="uq_backlink_record_site_url"
        ),
        **MYSQL,
    )
    op.create_index("ix_backlink_record_tier", "backlink_records", ["root_website_id", "backlink_tier"])
    op.create_index("ix_backlink_record_medium", "backlink_records", ["medium_id", "published_at"])
    op.create_index(
        "ix_backlink_record_statuses",
        "backlink_records",
        ["google_index_status", "indexnow_status", "backlink_verification_status"],
    )
    op.create_index("ix_backlink_record_parent", "backlink_records", ["parent_backlink_id"])
    op.create_index(
        "ix_backlink_record_next_check", "backlink_records", ["next_scheduled_check_at"]
    )

    op.create_table(
        "backlink_indexing_jobs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("job_uuid", sa.String(64), nullable=False, unique=True),
        sa.Column("trigger", sa.String(24), nullable=False, server_default="manual"),
        sa.Column(
            "website_id",
            sa.BigInteger(),
            sa.ForeignKey("websites.id", name="fk_bl_idx_job_website", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "medium_id",
            sa.BigInteger(),
            sa.ForeignKey("mediums.id", name="fk_bl_idx_job_medium", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("filters_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("requested_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("processed_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("progress_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("verified_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "google_indexed_count", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "indexnow_accepted_count", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("skipped_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("3")),
        sa.Column("backlink_ids_json", sa.JSON(), nullable=False),
        sa.Column("available_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("deferred_reason", sa.String(500), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        *_timestamps(),
        **MYSQL,
    )
    op.create_index(
        "ix_bl_idx_jobs_claim", "backlink_indexing_jobs", ["status", "available_at", "id"]
    )
    op.create_index(
        "ix_bl_idx_jobs_site", "backlink_indexing_jobs", ["website_id", "status"]
    )

    op.create_table(
        "backlink_indexing_results",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "backlink_record_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "backlink_records.id", name="fk_bl_idx_result_backlink", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("referring_url", sa.Text(), nullable=False),
        sa.Column("referring_url_hash", sa.String(64), nullable=False),
        sa.Column(
            "google_index_status",
            sa.String(32),
            nullable=False,
            server_default="not_checked",
        ),
        sa.Column(
            "google_request_status",
            sa.String(32),
            nullable=False,
            server_default="not_requested",
        ),
        sa.Column(
            "indexnow_status",
            sa.String(32),
            nullable=False,
            server_default="not_configured",
        ),
        sa.Column(
            "backlink_verification_status",
            sa.String(32),
            nullable=False,
            server_default="not_checked",
        ),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("final_url", sa.Text(), nullable=True),
        sa.Column("redirect_chain_json", sa.JSON(), nullable=False),
        sa.Column("http_accessible", sa.Boolean(), nullable=True),
        sa.Column(
            "login_required", sa.Boolean(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("robots_txt_allowed", sa.Boolean(), nullable=True),
        sa.Column("meta_robots", sa.String(255), nullable=True),
        sa.Column("x_robots_tag", sa.String(255), nullable=True),
        sa.Column("html_canonical_url", sa.Text(), nullable=True),
        sa.Column("is_indexable", sa.Boolean(), nullable=True),
        sa.Column("non_indexable_reason", sa.String(255), nullable=True),
        sa.Column("backlink_found", sa.Boolean(), nullable=True),
        sa.Column("found_destination_url", sa.Text(), nullable=True),
        sa.Column("found_anchor_text", sa.String(255), nullable=True),
        sa.Column("found_link_rel", sa.String(100), nullable=True),
        sa.Column("fetch_method", sa.String(24), nullable=True),
        sa.Column("content_fingerprint", sa.String(64), nullable=True),
        sa.Column(
            "google_property_config_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "indexing_provider_configurations.id",
                name="fk_bl_idx_res_gsc_cfg",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("google_property_url", sa.String(500), nullable=True),
        sa.Column("gsc_verdict", sa.String(100), nullable=True),
        sa.Column("gsc_coverage_state", sa.String(160), nullable=True),
        sa.Column("gsc_indexing_state", sa.String(100), nullable=True),
        sa.Column("gsc_robots_txt_state", sa.String(100), nullable=True),
        sa.Column("gsc_page_fetch_state", sa.String(100), nullable=True),
        sa.Column("gsc_google_canonical", sa.Text(), nullable=True),
        sa.Column("gsc_user_canonical", sa.Text(), nullable=True),
        sa.Column("gsc_last_crawl_time", sa.DateTime(), nullable=True),
        sa.Column("gsc_inspection_result_url", sa.Text(), nullable=True),
        sa.Column("gsc_inspected_at", sa.DateTime(), nullable=True),
        sa.Column("gsc_raw_json", sa.JSON(), nullable=True),
        sa.Column("google_requested_at", sa.DateTime(), nullable=True),
        sa.Column("google_request_note", sa.Text(), nullable=True),
        sa.Column("gsc_search_console_url", sa.Text(), nullable=True),
        sa.Column(
            "indexnow_config_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "indexing_provider_configurations.id",
                name="fk_bl_idx_res_inow_cfg",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column("indexnow_last_submitted_hash", sa.String(64), nullable=True),
        sa.Column("indexnow_last_http_status", sa.Integer(), nullable=True),
        sa.Column("indexnow_last_response", sa.Text(), nullable=True),
        sa.Column("indexnow_retry_after_at", sa.DateTime(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_submitted_at", sa.DateTime(), nullable=True),
        sa.Column("next_scheduled_check_at", sa.DateTime(), nullable=True),
        sa.Column("monitoring_started_at", sa.DateTime(), nullable=True),
        sa.Column("monitoring_expires_at", sa.DateTime(), nullable=True),
        sa.Column("check_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "consecutive_failures", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("backlink_record_id", name="uq_bl_idx_result_backlink"),
        **MYSQL,
    )
    op.create_index(
        "ix_bl_idx_results_url_hash",
        "backlink_indexing_results",
        ["referring_url_hash"],
    )
    op.create_index(
        "ix_bl_idx_results_next_check",
        "backlink_indexing_results",
        ["next_scheduled_check_at"],
    )

    op.create_table(
        "indexing_submission_history",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "job_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "backlink_indexing_jobs.id",
                name="fk_idx_sub_hist_job",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
        sa.Column(
            "backlink_record_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "backlink_records.id",
                name="fk_idx_sub_hist_backlink",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("host", sa.String(255), nullable=True),
        sa.Column("outcome", sa.String(48), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("retry_after_seconds", sa.Integer(), nullable=True),
        sa.Column("request_payload_json", sa.JSON(), nullable=True),
        sa.Column("response_payload_json", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        **MYSQL,
    )
    op.create_index(
        "ix_idx_sub_hist_bl_time",
        "indexing_submission_history",
        ["backlink_record_id", "created_at"],
    )
    op.create_index(
        "ix_idx_sub_hist_provider_time",
        "indexing_submission_history",
        ["provider", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("indexing_submission_history")
    op.drop_table("backlink_indexing_results")
    op.drop_table("backlink_indexing_jobs")
    op.drop_table("backlink_records")
    op.drop_table("indexing_host_verifications")
    op.drop_table("indexing_provider_configurations")
