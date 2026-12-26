from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.base import utc_now_naive
from app.models.social_integration import (
    SocialAccountAuthorization,
    SocialBusiness,
    SocialOAuthConnection,
    SocialOAuthStateSession,
    SocialPublishingAccount,
    WebsiteSocialAccountAssignment,
)


class SQLAlchemySocialIntegrationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    # ---- OAuth Connections ----
    def list_oauth_connections(
        self, *, platform_key: str | None = None
    ) -> list[SocialOAuthConnection]:
        stmt = select(SocialOAuthConnection).order_by(
            SocialOAuthConnection.platform_key.asc(), SocialOAuthConnection.id.asc()
        )
        if platform_key:
            stmt = stmt.where(SocialOAuthConnection.platform_key == platform_key)
        return list(self.db.scalars(stmt).all())

    def get_oauth_connection(self, connection_id: int) -> SocialOAuthConnection | None:
        return self.db.get(SocialOAuthConnection, connection_id)

    def get_oauth_connection_by_user(
        self, platform_key: str, external_user_id: str
    ) -> SocialOAuthConnection | None:
        return self.db.scalar(
            select(SocialOAuthConnection).where(
                SocialOAuthConnection.platform_key == platform_key,
                SocialOAuthConnection.external_user_id == external_user_id,
            )
        )

    def upsert_oauth_connection(
        self,
        *,
        platform_key: str,
        external_user_id: str,
        data: dict[str, Any],
        connection_id: int | None = None,
    ) -> SocialOAuthConnection:
        row = self.get_oauth_connection_by_user(platform_key, external_user_id)
        if row is None and connection_id is not None:
            candidate = self.get_oauth_connection(connection_id)
            if (
                candidate is not None
                and candidate.platform_key == platform_key
                and candidate.external_user_id.startswith("legacy_profile_")
            ):
                row = candidate
                row.external_user_id = external_user_id
        if row is None:
            row = SocialOAuthConnection(
                platform_key=platform_key,
                external_user_id=external_user_id,
                **data,
            )
            self.db.add(row)
        else:
            for key, value in data.items():
                setattr(row, key, value)
        self.db.commit()
        self.db.refresh(row)
        return row

    def update_oauth_connection(
        self, connection_id: int, data: dict[str, Any]
    ) -> SocialOAuthConnection | None:
        row = self.get_oauth_connection(connection_id)
        if row is None:
            return None
        for key, value in data.items():
            setattr(row, key, value)
        self.db.commit()
        self.db.refresh(row)
        return row

    # ---- OAuth State Sessions ----
    def create_state_session(self, data: dict[str, Any]) -> SocialOAuthStateSession:
        row = SocialOAuthStateSession(**data)
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def get_state_by_hash(self, state_hash: str) -> SocialOAuthStateSession | None:
        return self.db.scalar(
            select(SocialOAuthStateSession).where(
                SocialOAuthStateSession.state_hash == state_hash
            )
        )

    def mark_state_status(
        self, state_id: int, status_value: str, *, consumed_at: datetime | None = None
    ) -> None:
        row = self.db.get(SocialOAuthStateSession, state_id)
        if row is None:
            return
        row.status = status_value
        if consumed_at is not None:
            row.consumed_at = consumed_at
        self.db.commit()

    # ---- Businesses ----
    def list_businesses(self, *, platform_key: str | None = None) -> list[SocialBusiness]:
        stmt = select(SocialBusiness).order_by(SocialBusiness.name.asc(), SocialBusiness.id.asc())
        if platform_key:
            stmt = stmt.where(SocialBusiness.platform_key == platform_key)
        return list(self.db.scalars(stmt).all())

    def get_business(self, business_id: int) -> SocialBusiness | None:
        return self.db.get(SocialBusiness, business_id)

    def upsert_business(
        self,
        *,
        platform_key: str,
        external_business_id: str,
        name: str,
        metadata: dict[str, Any] | None = None,
    ) -> SocialBusiness:
        row = self.db.scalar(
            select(SocialBusiness).where(
                SocialBusiness.platform_key == platform_key,
                SocialBusiness.external_business_id == external_business_id,
            )
        )
        now = utc_now_naive()
        if row is None:
            row = SocialBusiness(
                platform_key=platform_key,
                external_business_id=external_business_id,
                name=name,
                metadata_json=dict(metadata or {}),
                last_synced_at=now,
            )
            self.db.add(row)
        else:
            row.name = name
            if metadata is not None:
                row.metadata_json = {**(row.metadata_json or {}), **metadata}
            row.last_synced_at = now
        self.db.flush()
        return row

    # ---- Centralized Publishing Accounts ----
    def list_publishing_accounts(
        self,
        *,
        platform_key: str | None = None,
        search: str | None = None,
        active_only: bool = False,
    ) -> list[SocialPublishingAccount]:
        stmt = select(SocialPublishingAccount).order_by(
            SocialPublishingAccount.platform_key.asc(),
            SocialPublishingAccount.account_name.asc(),
            SocialPublishingAccount.id.asc(),
        )
        if platform_key:
            stmt = stmt.where(SocialPublishingAccount.platform_key == platform_key)
        if active_only:
            stmt = stmt.where(SocialPublishingAccount.is_active.is_(True))
        if search and search.strip():
            like = f"%{search.strip().lower()}%"
            stmt = stmt.where(
                func.lower(SocialPublishingAccount.account_name).like(like)
                | func.lower(SocialPublishingAccount.external_account_id).like(like)
            )
        return list(self.db.scalars(stmt).all())

    def get_publishing_account(self, account_id: int) -> SocialPublishingAccount | None:
        return self.db.get(SocialPublishingAccount, account_id)

    def get_publishing_account_by_external(
        self, platform_key: str, external_account_id: str
    ) -> SocialPublishingAccount | None:
        return self.db.scalar(
            select(SocialPublishingAccount).where(
                SocialPublishingAccount.platform_key == platform_key,
                SocialPublishingAccount.external_account_id == external_account_id,
            )
        )

    def upsert_publishing_account(
        self,
        *,
        platform_key: str,
        external_account_id: str,
        data: dict[str, Any],
    ) -> SocialPublishingAccount:
        row = self.get_publishing_account_by_external(platform_key, external_account_id)
        if row is None:
            row = SocialPublishingAccount(
                platform_key=platform_key,
                external_account_id=external_account_id,
                **data,
            )
            self.db.add(row)
        else:
            for key, value in data.items():
                setattr(row, key, value)
        self.db.flush()
        return row

    def update_publishing_account(
        self, account_id: int, data: dict[str, Any]
    ) -> SocialPublishingAccount | None:
        row = self.get_publishing_account(account_id)
        if row is None:
            return None
        for key, value in data.items():
            setattr(row, key, value)
        self.db.commit()
        self.db.refresh(row)
        return row

    # ---- Per-OAuth Account Authorizations ----
    def list_authorizations_for_account(
        self, publishing_account_id: int
    ) -> list[SocialAccountAuthorization]:
        return list(
            self.db.scalars(
                select(SocialAccountAuthorization)
                .where(SocialAccountAuthorization.publishing_account_id == publishing_account_id)
                .order_by(SocialAccountAuthorization.id.asc())
            ).all()
        )

    def list_authorizations_for_oauth(
        self, oauth_connection_id: int
    ) -> list[SocialAccountAuthorization]:
        return list(
            self.db.scalars(
                select(SocialAccountAuthorization)
                .where(SocialAccountAuthorization.oauth_connection_id == oauth_connection_id)
                .order_by(SocialAccountAuthorization.id.asc())
            ).all()
        )

    def upsert_authorization(
        self,
        *,
        publishing_account_id: int,
        oauth_connection_id: int,
        data: dict[str, Any],
    ) -> SocialAccountAuthorization:
        row = self.db.scalar(
            select(SocialAccountAuthorization).where(
                SocialAccountAuthorization.publishing_account_id == publishing_account_id,
                SocialAccountAuthorization.oauth_connection_id == oauth_connection_id,
            )
        )
        if row is None:
            row = SocialAccountAuthorization(
                publishing_account_id=publishing_account_id,
                oauth_connection_id=oauth_connection_id,
                **data,
            )
            self.db.add(row)
        else:
            for key, value in data.items():
                setattr(row, key, value)
        self.db.flush()
        return row

    # ---- Website Assignments ----
    def list_assignments_for_website(
        self, website_id: int, *, active_only: bool = False
    ) -> list[WebsiteSocialAccountAssignment]:
        stmt = (
            select(WebsiteSocialAccountAssignment)
            .where(WebsiteSocialAccountAssignment.website_id == website_id)
            .order_by(WebsiteSocialAccountAssignment.id.asc())
        )
        if active_only:
            stmt = stmt.where(WebsiteSocialAccountAssignment.is_active.is_(True))
        return list(self.db.scalars(stmt).all())

    def list_assignments_for_account(
        self, publishing_account_id: int, *, active_only: bool = False
    ) -> list[WebsiteSocialAccountAssignment]:
        stmt = (
            select(WebsiteSocialAccountAssignment)
            .where(WebsiteSocialAccountAssignment.publishing_account_id == publishing_account_id)
            .order_by(WebsiteSocialAccountAssignment.website_id.asc())
        )
        if active_only:
            stmt = stmt.where(WebsiteSocialAccountAssignment.is_active.is_(True))
        return list(self.db.scalars(stmt).all())

    def get_assignment(self, assignment_id: int) -> WebsiteSocialAccountAssignment | None:
        return self.db.get(WebsiteSocialAccountAssignment, assignment_id)

    def get_assignment_pair(
        self, website_id: int, publishing_account_id: int
    ) -> WebsiteSocialAccountAssignment | None:
        return self.db.scalar(
            select(WebsiteSocialAccountAssignment).where(
                WebsiteSocialAccountAssignment.website_id == website_id,
                WebsiteSocialAccountAssignment.publishing_account_id == publishing_account_id,
            )
        )

    def create_assignment(self, data: dict[str, Any]) -> WebsiteSocialAccountAssignment:
        row = WebsiteSocialAccountAssignment(**data)
        self.db.add(row)
        self.db.flush()
        return row

    def delete_assignment(self, assignment: WebsiteSocialAccountAssignment) -> None:
        self.db.delete(assignment)
        self.db.flush()
