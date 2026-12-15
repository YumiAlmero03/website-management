from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin, utc_now_naive


class IndexingProviderConfiguration(TimestampMixin, Base):
    __tablename__ = "indexing_provider_configurations"
    __table_args__ = (
        Index("ix_idx_provider_type_enabled", "provider_type", "is_enabled"),
        Index("ix_idx_provider_hostname", "hostname"),
        Index("ix_idx_provider_source_site", "source_website_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider_type: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    hostname: Mapped[str | None] = mapped_column(String(255), nullable=True)
    indexnow_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    key_location: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    api_endpoint: Mapped[str | None] = mapped_column(String(500), nullable=True)
    host_verification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unverified", server_default="unverified"
    )
    auth_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_website_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_idx_provider_source_site", ondelete="SET NULL"),
        nullable=True,
    )
    encrypted_credentials_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    property_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    property_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    available_properties_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    connection_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_tested", server_default="not_tested"
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    last_verification_message: Mapped[str | None] = mapped_column(String(500), nullable=True)


class IndexingHostVerification(TimestampMixin, Base):
    __tablename__ = "indexing_host_verifications"
    __table_args__ = (
        Index("ix_idx_host_verif_config_time", "provider_config_id", "checked_at"),
        Index("ix_idx_host_verif_host", "hostname", "checked_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider_config_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "indexing_provider_configurations.id",
            name="fk_idx_host_verif_config",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    hostname: Mapped[str] = mapped_column(String(255), nullable=False)
    verification_method: Mapped[str] = mapped_column(String(32), nullable=False)
    key_location: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    expected_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_excerpt: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now_naive)


class BacklinkRecord(TimestampMixin, Base):
    __tablename__ = "backlink_records"
    __table_args__ = (
        UniqueConstraint(
            "root_website_id", "referring_url_hash", name="uq_backlink_record_site_url"
        ),
        UniqueConstraint(
            "root_website_id", "manual_platform_slot", name="uq_backlink_record_site_manual_slot"
        ),
        Index("ix_backlink_record_tier", "root_website_id", "backlink_tier"),
        Index("ix_backlink_record_medium", "medium_id", "published_at"),
        Index("ix_backlink_record_manual_platform", "root_website_id", "manual_platform_id"),
        Index(
            "ix_backlink_record_statuses",
            "google_index_status",
            "indexnow_status",
            "backlink_verification_status",
        ),
        Index("ix_backlink_record_parent", "parent_backlink_id"),
        Index("ix_backlink_record_next_check", "next_scheduled_check_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    root_website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_backlink_rec_website", ondelete="CASCADE"),
        nullable=False,
    )
    backlink_tier: Mapped[str] = mapped_column(
        String(16), nullable=False, default="tier_1", server_default="tier_1"
    )
    medium_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("mediums.id", name="fk_backlink_rec_medium", ondelete="SET NULL"),
        nullable=True,
    )
    manual_platform_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "medium_platforms.id",
            name="fk_backlink_rec_manual_platform",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    manual_platform_slot: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    duplicate_review_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    parent_backlink_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("backlink_records.id", name="fk_backlink_rec_parent", ondelete="SET NULL"),
        nullable=True,
    )
    referring_url: Mapped[str] = mapped_column(Text, nullable=False)
    referring_url_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    referring_host: Mapped[str] = mapped_column(String(255), nullable=False)
    destination_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_content_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "website_contents.id", name="fk_backlink_rec_target_content", ondelete="SET NULL"
        ),
        nullable=True,
    )
    anchor_text: Mapped[str | None] = mapped_column(String(255), nullable=True)
    link_rel: Mapped[str | None] = mapped_column(String(100), nullable=True)
    platform_key: Mapped[str] = mapped_column(
        String(64), nullable=False, default="custom", server_default="custom"
    )
    medium_account_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    source_kind: Mapped[str] = mapped_column(
        String(32), nullable=False, default="manual", server_default="manual"
    )
    article_publication_record_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "article_publication_records.id",
            name="fk_backlink_rec_art_pub",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    publication_record_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("publication_records.id", name="fk_backlink_rec_pub", ondelete="SET NULL"),
        nullable=True,
    )
    social_post_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("social_posts.id", name="fk_backlink_rec_social_post", ondelete="SET NULL"),
        nullable=True,
    )
    medium_reservation_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "medium_publication_reservations.id",
            name="fk_backlink_rec_reservation",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    publication_history_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    backlink_verification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_checked", server_default="not_checked"
    )
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    http_accessible: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    google_index_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_checked", server_default="not_checked"
    )
    google_request_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_requested", server_default="not_requested"
    )
    indexnow_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_configured", server_default="not_configured"
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    last_submitted_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    next_scheduled_check_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class BacklinkIndexingJob(TimestampMixin, Base):
    __tablename__ = "backlink_indexing_jobs"
    __table_args__ = (
        Index("ix_bl_idx_jobs_claim", "status", "available_at", "id"),
        Index("ix_bl_idx_jobs_site", "website_id", "status"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_uuid: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    trigger: Mapped[str] = mapped_column(
        String(24), nullable=False, default="manual", server_default="manual"
    )
    website_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_bl_idx_job_website", ondelete="SET NULL"),
        nullable=True,
    )
    medium_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("mediums.id", name="fk_bl_idx_job_medium", ondelete="SET NULL"),
        nullable=True,
    )
    filters_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="queued", server_default="queued"
    )
    requested_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    processed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    progress_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    verified_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    google_indexed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    indexnow_accepted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    twoindex_accepted_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    backlink_ids_json: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(), nullable=False, default=utc_now_naive
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    deferred_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)


class BacklinkIndexingResult(TimestampMixin, Base):
    __tablename__ = "backlink_indexing_results"
    __table_args__ = (
        UniqueConstraint("backlink_record_id", name="uq_bl_idx_result_backlink"),
        Index("ix_bl_idx_results_url_hash", "referring_url_hash"),
        Index("ix_bl_idx_results_next_check", "next_scheduled_check_at"),
        Index("ix_bl_idx_results_twoindex_url", "twoindex_project_id", "referring_url_hash"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    backlink_record_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "backlink_records.id", name="fk_bl_idx_result_backlink", ondelete="CASCADE"
        ),
        nullable=False,
    )
    referring_url: Mapped[str] = mapped_column(Text, nullable=False)
    referring_url_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    google_index_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_checked", server_default="not_checked"
    )
    google_request_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_requested", server_default="not_requested"
    )
    indexnow_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_configured", server_default="not_configured"
    )
    backlink_verification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_checked", server_default="not_checked"
    )
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    redirect_chain_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    http_accessible: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    login_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    robots_txt_allowed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    meta_robots: Mapped[str | None] = mapped_column(String(255), nullable=True)
    x_robots_tag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    html_canonical_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_indexable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    non_indexable_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    backlink_found: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    found_destination_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    found_anchor_text: Mapped[str | None] = mapped_column(String(255), nullable=True)
    found_link_rel: Mapped[str | None] = mapped_column(String(100), nullable=True)
    fetch_method: Mapped[str | None] = mapped_column(String(24), nullable=True)
    content_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    google_property_config_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "indexing_provider_configurations.id",
            name="fk_bl_idx_res_gsc_cfg",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    google_property_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    gsc_verdict: Mapped[str | None] = mapped_column(String(100), nullable=True)
    gsc_coverage_state: Mapped[str | None] = mapped_column(String(160), nullable=True)
    gsc_indexing_state: Mapped[str | None] = mapped_column(String(100), nullable=True)
    gsc_robots_txt_state: Mapped[str | None] = mapped_column(String(100), nullable=True)
    gsc_page_fetch_state: Mapped[str | None] = mapped_column(String(100), nullable=True)
    gsc_google_canonical: Mapped[str | None] = mapped_column(Text, nullable=True)
    gsc_user_canonical: Mapped[str | None] = mapped_column(Text, nullable=True)
    gsc_last_crawl_time: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    gsc_inspection_result_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    gsc_inspected_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    gsc_raw_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    google_requested_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    google_request_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    gsc_search_console_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexnow_config_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "indexing_provider_configurations.id",
            name="fk_bl_idx_res_inow_cfg",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    indexnow_last_submitted_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    indexnow_last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    indexnow_last_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexnow_retry_after_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    twoindex_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    twoindex_project_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    twoindex_provider_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    twoindex_last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    twoindex_last_response: Mapped[str | None] = mapped_column(Text, nullable=True)
    twoindex_retry_after_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    twoindex_submitted_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    last_submitted_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    next_scheduled_check_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    monitoring_started_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    monitoring_expires_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    check_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class IndexingSubmissionHistory(Base):
    __tablename__ = "indexing_submission_history"
    __table_args__ = (
        Index("ix_idx_sub_hist_bl_time", "backlink_record_id", "created_at"),
        Index("ix_idx_sub_hist_provider_time", "provider", "created_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("backlink_indexing_jobs.id", name="fk_idx_sub_hist_job", ondelete="SET NULL"),
        nullable=True,
    )
    backlink_record_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("backlink_records.id", name="fk_idx_sub_hist_backlink", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    outcome: Mapped[str] = mapped_column(String(48), nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retry_after_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    response_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now_naive)
