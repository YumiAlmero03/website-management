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
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin, utc_now_naive


class SocialOAuthConnection(TimestampMixin, Base):
    """Centralized OAuth authorization for a social platform user account."""

    __tablename__ = "social_oauth_connections"
    __table_args__ = (
        UniqueConstraint(
            "platform_key", "external_user_id", name="uq_social_oauth_platform_user"
        ),
        Index("ix_social_oauth_platform_status", "platform_key", "status"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    platform_key: Mapped[str] = mapped_column(String(64), nullable=False)
    external_user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    account_name: Mapped[str] = mapped_column(String(255), nullable=False)
    account_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    profile_image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    auth_method: Mapped[str] = mapped_column(
        String(32), nullable=False, default="oauth2", server_default="oauth2"
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="connected", server_default="connected"
    )
    include_business_pages: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    api_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    granted_permissions_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    missing_permissions_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    # Fernet-encrypted secrets; never serialized to frontend responses.
    encrypted_app_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_app_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_access_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    refresh_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class SocialOAuthStateSession(Base):
    """Single-use CSRF state for centralized Settings > Social Media Integrations OAuth."""

    __tablename__ = "social_oauth_state_sessions"
    __table_args__ = (
        UniqueConstraint("state_hash", name="uq_social_oauth_state_hash"),
        Index("ix_social_oauth_state_platform", "platform_key", "status"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    platform_key: Mapped[str] = mapped_column(String(64), nullable=False)
    oauth_connection_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "social_oauth_connections.id",
            name="fk_social_oauth_state_conn",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    redirect_uri: Mapped[str] = mapped_column(String(500), nullable=False)
    include_business_pages: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    encrypted_app_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_app_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    encrypted_code_verifier: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_scopes_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", server_default="pending"
    )
    initiated_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", name="fk_social_oauth_state_user", ondelete="SET NULL"),
        nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(),
        nullable=False,
        default=utc_now_naive,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class SocialBusiness(TimestampMixin, Base):
    """Discovered Meta Business Portfolio or platform business container."""

    __tablename__ = "social_businesses"
    __table_args__ = (
        UniqueConstraint(
            "platform_key", "external_business_id", name="uq_social_business_platform_ext"
        ),
        Index("ix_social_businesses_platform", "platform_key"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    platform_key: Mapped[str] = mapped_column(String(64), nullable=False)
    external_business_id: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class SocialPublishingAccount(TimestampMixin, Base):
    """Centralized deduplicated registry of social publishing accounts (e.g., Facebook Pages)."""

    __tablename__ = "social_publishing_accounts"
    __table_args__ = (
        UniqueConstraint(
            "platform_key", "external_account_id", name="uq_social_pub_account_platform_ext"
        ),
        Index("ix_social_pub_account_platform_active", "platform_key", "is_active"),
        Index("ix_social_pub_account_medium", "medium_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    platform_key: Mapped[str] = mapped_column(String(64), nullable=False)
    external_account_id: Mapped[str] = mapped_column(String(255), nullable=False)
    account_name: Mapped[str] = mapped_column(String(255), nullable=False)
    account_type: Mapped[str] = mapped_column(
        String(64), nullable=False, default="facebook_page", server_default="facebook_page"
    )
    profile_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    profile_image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    category: Mapped[str | None] = mapped_column(String(150), nullable=True)
    medium_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("mediums.id", name="fk_social_pub_account_medium", ondelete="SET NULL"),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="discovered", server_default="discovered"
    )
    publishing_permitted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    permissions_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    business_associations_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)


class SocialAccountAuthorization(TimestampMixin, Base):
    """Per-OAuth-connection authorization record for a deduplicated SocialPublishingAccount."""

    __tablename__ = "social_account_authorizations"
    __table_args__ = (
        UniqueConstraint(
            "publishing_account_id",
            "oauth_connection_id",
            name="uq_social_account_auth_pair",
        ),
        Index("ix_social_account_auth_oauth", "oauth_connection_id", "status"),
        Index("ix_social_account_auth_business", "business_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    publishing_account_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "social_publishing_accounts.id",
            name="fk_social_acc_auth_account",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    oauth_connection_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "social_oauth_connections.id",
            name="fk_social_acc_auth_oauth",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    business_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("social_businesses.id", name="fk_social_acc_auth_business", ondelete="SET NULL"),
        nullable=True,
    )
    relationship_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="direct", server_default="direct"
    )
    encrypted_page_access_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    tasks_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    granted_permissions_json: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )
    publishing_permitted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="discovered", server_default="discovered"
    )
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)


class WebsiteSocialAccountAssignment(TimestampMixin, Base):
    """Connects a centralized SocialPublishingAccount to a Website (many-to-many)."""

    __tablename__ = "website_social_account_assignments"
    __table_args__ = (
        UniqueConstraint(
            "website_id",
            "publishing_account_id",
            name="uq_website_social_account_pair",
        ),
        Index("ix_wsaa_website_active", "website_id", "is_active"),
        Index("ix_wsaa_account_active", "publishing_account_id", "is_active"),
        Index("ix_wsaa_profile", "social_profile_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_wsaa_website", ondelete="CASCADE"),
        nullable=False,
    )
    publishing_account_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "social_publishing_accounts.id",
            name="fk_wsaa_pub_account",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    social_profile_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("social_profiles.id", name="fk_wsaa_social_profile", ondelete="SET NULL"),
        nullable=True,
    )
    medium_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("mediums.id", name="fk_wsaa_medium", ondelete="SET NULL"),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    website_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    assigned_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("users.id", name="fk_wsaa_assigned_by", ondelete="SET NULL"),
        nullable=True,
    )
