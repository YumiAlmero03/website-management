"""Add centralized social OAuth connections, business registry, publishing accounts, and website assignments."""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "20261226_0041"
down_revision = "20261222_0040"
branch_labels = None
depends_on = None

MYSQL_KWARGS: dict[str, Any] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "social_oauth_connections" not in tables:
        op.create_table(
            "social_oauth_connections",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("platform_key", sa.String(64), nullable=False),
            sa.Column("external_user_id", sa.String(255), nullable=False),
            sa.Column("account_name", sa.String(255), nullable=False),
            sa.Column("account_email", sa.String(255), nullable=True),
            sa.Column("profile_image_url", sa.String(500), nullable=True),
            sa.Column("auth_method", sa.String(32), nullable=False, server_default="oauth2"),
            sa.Column("status", sa.String(32), nullable=False, server_default="connected"),
            sa.Column(
                "include_business_pages", sa.Boolean(), nullable=False, server_default=sa.text("1")
            ),
            sa.Column("api_version", sa.String(32), nullable=True),
            sa.Column("granted_permissions_json", sa.JSON(), nullable=False),
            sa.Column("missing_permissions_json", sa.JSON(), nullable=False),
            sa.Column("encrypted_app_id", sa.Text(), nullable=True),
            sa.Column("encrypted_app_secret", sa.Text(), nullable=True),
            sa.Column("encrypted_access_token", sa.Text(), nullable=True),
            sa.Column("encrypted_refresh_token", sa.Text(), nullable=True),
            sa.Column("token_expires_at", sa.DateTime(), nullable=True),
            sa.Column("refresh_token_expires_at", sa.DateTime(), nullable=True),
            sa.Column("last_synced_at", sa.DateTime(), nullable=True),
            sa.Column("last_tested_at", sa.DateTime(), nullable=True),
            sa.Column("last_error_code", sa.String(64), nullable=True),
            sa.Column("last_error_message", sa.String(500), nullable=True),
            sa.Column("metadata_json", sa.JSON(), nullable=False),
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
            sa.UniqueConstraint(
                "platform_key", "external_user_id", name="uq_social_oauth_platform_user"
            ),
            **MYSQL_KWARGS,
        )
        op.create_index(
            "ix_social_oauth_platform_status",
            "social_oauth_connections",
            ["platform_key", "status"],
        )

    if "social_oauth_state_sessions" not in tables:
        op.create_table(
            "social_oauth_state_sessions",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("state_hash", sa.String(64), nullable=False),
            sa.Column("platform_key", sa.String(64), nullable=False),
            sa.Column(
                "oauth_connection_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "social_oauth_connections.id",
                    name="fk_social_oauth_state_conn",
                    ondelete="SET NULL",
                ),
                nullable=True,
            ),
            sa.Column("redirect_uri", sa.String(500), nullable=False),
            sa.Column(
                "include_business_pages", sa.Boolean(), nullable=False, server_default=sa.text("1")
            ),
            sa.Column("encrypted_app_id", sa.Text(), nullable=True),
            sa.Column("encrypted_app_secret", sa.Text(), nullable=True),
            sa.Column("encrypted_code_verifier", sa.Text(), nullable=True),
            sa.Column("requested_scopes_json", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
            sa.Column(
                "initiated_by",
                sa.BigInteger(),
                sa.ForeignKey("users.id", name="fk_social_oauth_state_user", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("consumed_at", sa.DateTime(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
            sa.UniqueConstraint("state_hash", name="uq_social_oauth_state_hash"),
            **MYSQL_KWARGS,
        )
        op.create_index(
            "ix_social_oauth_state_platform",
            "social_oauth_state_sessions",
            ["platform_key", "status"],
        )

    if "social_businesses" not in tables:
        op.create_table(
            "social_businesses",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("platform_key", sa.String(64), nullable=False),
            sa.Column("external_business_id", sa.String(255), nullable=False),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("metadata_json", sa.JSON(), nullable=False),
            sa.Column("last_synced_at", sa.DateTime(), nullable=True),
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
            sa.UniqueConstraint(
                "platform_key", "external_business_id", name="uq_social_business_platform_ext"
            ),
            **MYSQL_KWARGS,
        )
        op.create_index("ix_social_businesses_platform", "social_businesses", ["platform_key"])

    if "social_publishing_accounts" not in tables:
        op.create_table(
            "social_publishing_accounts",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("platform_key", sa.String(64), nullable=False),
            sa.Column("external_account_id", sa.String(255), nullable=False),
            sa.Column("account_name", sa.String(255), nullable=False),
            sa.Column(
                "account_type", sa.String(64), nullable=False, server_default="facebook_page"
            ),
            sa.Column("profile_url", sa.String(500), nullable=True),
            sa.Column("profile_image_url", sa.String(500), nullable=True),
            sa.Column("category", sa.String(150), nullable=True),
            sa.Column(
                "medium_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "mediums.id", name="fk_social_pub_account_medium", ondelete="SET NULL"
                ),
                nullable=True,
            ),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
            sa.Column("status", sa.String(32), nullable=False, server_default="discovered"),
            sa.Column(
                "publishing_permitted", sa.Boolean(), nullable=False, server_default=sa.text("0")
            ),
            sa.Column("permissions_json", sa.JSON(), nullable=False),
            sa.Column("business_associations_json", sa.JSON(), nullable=False),
            sa.Column("metadata_json", sa.JSON(), nullable=False),
            sa.Column("last_synced_at", sa.DateTime(), nullable=True),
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
            sa.UniqueConstraint(
                "platform_key", "external_account_id", name="uq_social_pub_account_platform_ext"
            ),
            **MYSQL_KWARGS,
        )
        op.create_index(
            "ix_social_pub_account_platform_active",
            "social_publishing_accounts",
            ["platform_key", "is_active"],
        )
        op.create_index(
            "ix_social_pub_account_medium", "social_publishing_accounts", ["medium_id"]
        )

    if "social_account_authorizations" not in tables:
        op.create_table(
            "social_account_authorizations",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column(
                "publishing_account_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "social_publishing_accounts.id",
                    name="fk_social_acc_auth_account",
                    ondelete="CASCADE",
                ),
                nullable=False,
            ),
            sa.Column(
                "oauth_connection_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "social_oauth_connections.id",
                    name="fk_social_acc_auth_oauth",
                    ondelete="CASCADE",
                ),
                nullable=False,
            ),
            sa.Column(
                "business_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "social_businesses.id",
                    name="fk_social_acc_auth_business",
                    ondelete="SET NULL",
                ),
                nullable=True,
            ),
            sa.Column("relationship_type", sa.String(32), nullable=False, server_default="direct"),
            sa.Column("encrypted_page_access_token", sa.Text(), nullable=True),
            sa.Column("token_expires_at", sa.DateTime(), nullable=True),
            sa.Column("tasks_json", sa.JSON(), nullable=False),
            sa.Column("granted_permissions_json", sa.JSON(), nullable=False),
            sa.Column(
                "publishing_permitted", sa.Boolean(), nullable=False, server_default=sa.text("0")
            ),
            sa.Column("status", sa.String(32), nullable=False, server_default="discovered"),
            sa.Column("last_verified_at", sa.DateTime(), nullable=True),
            sa.Column("last_error_message", sa.String(500), nullable=True),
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
            sa.UniqueConstraint(
                "publishing_account_id",
                "oauth_connection_id",
                name="uq_social_account_auth_pair",
            ),
            **MYSQL_KWARGS,
        )
        op.create_index(
            "ix_social_account_auth_oauth",
            "social_account_authorizations",
            ["oauth_connection_id", "status"],
        )
        op.create_index(
            "ix_social_account_auth_business",
            "social_account_authorizations",
            ["business_id"],
        )

    if "website_social_account_assignments" not in tables:
        op.create_table(
            "website_social_account_assignments",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column(
                "website_id",
                sa.BigInteger(),
                sa.ForeignKey("websites.id", name="fk_wsaa_website", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "publishing_account_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "social_publishing_accounts.id",
                    name="fk_wsaa_pub_account",
                    ondelete="CASCADE",
                ),
                nullable=False,
            ),
            sa.Column(
                "social_profile_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "social_profiles.id", name="fk_wsaa_social_profile", ondelete="SET NULL"
                ),
                nullable=True,
            ),
            sa.Column(
                "medium_id",
                sa.BigInteger(),
                sa.ForeignKey("mediums.id", name="fk_wsaa_medium", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
            sa.Column("website_instructions", sa.Text(), nullable=True),
            sa.Column(
                "assigned_by",
                sa.BigInteger(),
                sa.ForeignKey("users.id", name="fk_wsaa_assigned_by", ondelete="SET NULL"),
                nullable=True,
            ),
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
            sa.UniqueConstraint(
                "website_id",
                "publishing_account_id",
                name="uq_website_social_account_pair",
            ),
            **MYSQL_KWARGS,
        )
        op.create_index(
            "ix_wsaa_website_active",
            "website_social_account_assignments",
            ["website_id", "is_active"],
        )
        op.create_index(
            "ix_wsaa_account_active",
            "website_social_account_assignments",
            ["publishing_account_id", "is_active"],
        )
        op.create_index(
            "ix_wsaa_profile", "website_social_account_assignments", ["social_profile_id"]
        )

    sp_cols = {c["name"] for c in inspector.get_columns("social_profiles")}
    if "publishing_account_id" not in sp_cols:
        op.add_column(
            "social_profiles",
            sa.Column(
                "publishing_account_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "social_publishing_accounts.id",
                    name="fk_social_profile_pub_account",
                    ondelete="SET NULL",
                ),
                nullable=True,
            ),
        )
        op.create_index(
            "ix_social_profiles_pub_account", "social_profiles", ["publishing_account_id"]
        )

    res_cols = {c["name"] for c in inspector.get_columns("medium_publication_reservations")}
    if "publishing_account_id" not in res_cols:
        op.add_column(
            "medium_publication_reservations",
            sa.Column(
                "publishing_account_id",
                sa.BigInteger(),
                sa.ForeignKey(
                    "social_publishing_accounts.id",
                    name="fk_medium_reservation_pub_account",
                    ondelete="SET NULL",
                ),
                nullable=True,
            ),
        )
        op.create_index(
            "ix_medium_reservations_pub_account",
            "medium_publication_reservations",
            ["publishing_account_id"],
        )
    res_uniques = {u["name"] for u in inspector.get_unique_constraints("medium_publication_reservations")}
    if "uq_reservation_pub_account_slot" not in res_uniques:
        op.create_unique_constraint(
            "uq_reservation_pub_account_slot",
            "medium_publication_reservations",
            ["publishing_account_id", "scheduled_at"],
        )

    _migrate_legacy_facebook_profiles(bind)


def _migrate_legacy_facebook_profiles(bind: sa.Connection) -> None:
    """Non-destructively migrate existing website Facebook API profiles into centralized registry."""
    rows = bind.execute(
        sa.text(
            """
            SELECT
                sp.id AS profile_id,
                sp.website_id,
                sp.medium_id,
                sp.profile_name,
                sp.profile_url,
                sp.external_account_id AS sp_ext_id,
                sp.profile_image_url,
                sp.is_active,
                sp.publishing_method,
                sp.platform_ai_instructions,
                sp.encrypted_app_id,
                sp.encrypted_app_secret,
                sp.encrypted_access_token,
                sp.encrypted_refresh_token,
                sp.token_expires_at,
                spc.connection_status,
                spc.external_account_id AS conn_ext_id,
                spc.target_resource_id,
                spc.target_resource_name,
                spc.profile_url AS conn_profile_url,
                spc.granted_scopes_json,
                spc.missing_scopes_json,
                spc.eligibility_status,
                spc.api_version,
                spc.last_verified_at
            FROM social_profiles sp
            JOIN platforms p ON p.id = sp.platform_id
            LEFT JOIN social_profile_connections spc ON spc.social_profile_id = sp.id
            WHERE p.platform_key = 'facebook'
              AND sp.publishing_method = 'api'
              AND sp.publishing_account_id IS NULL
            ORDER BY sp.id ASC
            """
        )
    ).mappings().all()

    for row in rows:
        page_id = (
            row["target_resource_id"]
            or row["conn_ext_id"]
            or row["sp_ext_id"]
            or ""
        ).strip()
        has_token = bool(row["encrypted_access_token"] or row["encrypted_refresh_token"])
        if not page_id and not has_token:
            continue

        ext_user_id = f"legacy_profile_{row['profile_id']}"
        oauth_status = "connected" if has_token else "reauthorization_required"
        if row["connection_status"] in {"expired", "disconnected", "error", "missing_permissions"}:
            oauth_status = row["connection_status"]

        granted = row["granted_scopes_json"] or []
        if isinstance(granted, str):
            try:
                granted = json.loads(granted)
            except ValueError:
                granted = []
        missing = row["missing_scopes_json"] or []
        if isinstance(missing, str):
            try:
                missing = json.loads(missing)
            except ValueError:
                missing = []

        meta: dict[str, Any] = {
            "migrated_from_social_profile_id": int(row["profile_id"]),
            "migration_review_required": not bool(page_id) or not has_token,
        }
        if not page_id:
            meta["migration_note"] = (
                "Legacy Facebook profile had credentials without a confirmed Page ID. "
                "Reconnect in Settings > Social Media Integrations to discover Pages."
            )

        existing_oauth = bind.execute(
            sa.text(
                "SELECT id FROM social_oauth_connections "
                "WHERE platform_key = 'facebook' AND external_user_id = :uid"
            ),
            {"uid": ext_user_id},
        ).scalar()

        if existing_oauth is None:
            res = bind.execute(
                sa.text(
                    """
                    INSERT INTO social_oauth_connections (
                        platform_key, external_user_id, account_name, auth_method, status,
                        include_business_pages, api_version, granted_permissions_json,
                        missing_permissions_json, encrypted_app_id, encrypted_app_secret,
                        encrypted_access_token, encrypted_refresh_token, token_expires_at,
                        last_tested_at, metadata_json
                    ) VALUES (
                        'facebook', :uid, :name, 'oauth2', :status,
                        1, :api_version, :granted, :missing,
                        :app_id, :app_secret, :access_token, :refresh_token, :expires_at,
                        :verified_at, :meta
                    )
                    """
                ),
                {
                    "uid": ext_user_id,
                    "name": f"{row['profile_name']} (Migrated)",
                    "status": oauth_status,
                    "api_version": row["api_version"] or "v27.0",
                    "granted": json.dumps(granted),
                    "missing": json.dumps(missing),
                    "app_id": row["encrypted_app_id"],
                    "app_secret": row["encrypted_app_secret"],
                    "access_token": row["encrypted_refresh_token"] or row["encrypted_access_token"],
                    "refresh_token": row["encrypted_refresh_token"],
                    "expires_at": row["token_expires_at"],
                    "verified_at": row["last_verified_at"],
                    "meta": json.dumps(meta),
                },
            )
            oauth_id = int(res.lastrowid)
        else:
            oauth_id = int(existing_oauth)

        if not page_id:
            continue

        pub_permitted = bool(
            has_token
            and row["connection_status"] in {"connected", "expiring_soon"}
            and row["eligibility_status"] == "eligible"
        )
        acc_status = (
            "publishing_permitted"
            if pub_permitted
            else ("connected" if has_token else "reauthorization_required")
        )

        existing_acc = bind.execute(
            sa.text(
                "SELECT id FROM social_publishing_accounts "
                "WHERE platform_key = 'facebook' AND external_account_id = :pid"
            ),
            {"pid": page_id},
        ).scalar()

        if existing_acc is None:
            acc_res = bind.execute(
                sa.text(
                    """
                    INSERT INTO social_publishing_accounts (
                        platform_key, external_account_id, account_name, account_type,
                        profile_url, profile_image_url, medium_id, is_active, status,
                        publishing_permitted, permissions_json, business_associations_json,
                        metadata_json
                    ) VALUES (
                        'facebook', :pid, :name, 'facebook_page',
                        :url, :img, :medium_id, :active, :status,
                        :permitted, :perms, '[]', :meta
                    )
                    """
                ),
                {
                    "pid": page_id,
                    "name": row["target_resource_name"] or row["profile_name"],
                    "url": row["conn_profile_url"] or row["profile_url"],
                    "img": row["profile_image_url"],
                    "medium_id": row["medium_id"],
                    "active": 1 if row["is_active"] else 0,
                    "status": acc_status,
                    "permitted": 1 if pub_permitted else 0,
                    "perms": json.dumps(granted),
                    "meta": json.dumps(
                        {"migrated_from_social_profile_id": int(row["profile_id"])}
                    ),
                },
            )
            pub_acc_id = int(acc_res.lastrowid)
        else:
            pub_acc_id = int(existing_acc)

        bind.execute(
            sa.text(
                """
                INSERT IGNORE INTO social_account_authorizations (
                    publishing_account_id, oauth_connection_id, relationship_type,
                    encrypted_page_access_token, token_expires_at, tasks_json,
                    granted_permissions_json, publishing_permitted, status, last_verified_at
                ) VALUES (
                    :acc_id, :oauth_id, 'direct',
                    :page_token, :expires_at, '[]',
                    :perms, :permitted, :status, :verified_at
                )
                """
            ),
            {
                "acc_id": pub_acc_id,
                "oauth_id": oauth_id,
                "page_token": row["encrypted_access_token"],
                "expires_at": row["token_expires_at"],
                "perms": json.dumps(granted),
                "permitted": 1 if pub_permitted else 0,
                "status": acc_status,
                "verified_at": row["last_verified_at"],
            },
        )

        bind.execute(
            sa.text(
                """
                INSERT IGNORE INTO website_social_account_assignments (
                    website_id, publishing_account_id, social_profile_id, medium_id,
                    is_active, website_instructions
                ) VALUES (
                    :site_id, :acc_id, :profile_id, :medium_id, :active, :instructions
                )
                """
            ),
            {
                "site_id": row["website_id"],
                "acc_id": pub_acc_id,
                "profile_id": row["profile_id"],
                "medium_id": row["medium_id"],
                "active": 1 if row["is_active"] else 0,
                "instructions": row["platform_ai_instructions"],
            },
        )

        bind.execute(
            sa.text(
                "UPDATE social_profiles SET publishing_account_id = :acc_id WHERE id = :pid"
            ),
            {"acc_id": pub_acc_id, "pid": row["profile_id"]},
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    res_uniques = {u["name"] for u in inspector.get_unique_constraints("medium_publication_reservations")}
    if "uq_reservation_pub_account_slot" in res_uniques:
        op.drop_constraint(
            "uq_reservation_pub_account_slot", "medium_publication_reservations", type_="unique"
        )
    res_cols = {c["name"] for c in inspector.get_columns("medium_publication_reservations")}
    if "publishing_account_id" in res_cols:
        op.drop_constraint(
            "fk_medium_reservation_pub_account",
            "medium_publication_reservations",
            type_="foreignkey",
        )
        op.drop_index("ix_medium_reservations_pub_account", "medium_publication_reservations")
        op.drop_column("medium_publication_reservations", "publishing_account_id")

    sp_cols = {c["name"] for c in inspector.get_columns("social_profiles")}
    if "publishing_account_id" in sp_cols:
        op.drop_constraint("fk_social_profile_pub_account", "social_profiles", type_="foreignkey")
        op.drop_index("ix_social_profiles_pub_account", "social_profiles")
        op.drop_column("social_profiles", "publishing_account_id")

    for name in (
        "website_social_account_assignments",
        "social_account_authorizations",
        "social_publishing_accounts",
        "social_businesses",
        "social_oauth_state_sessions",
        "social_oauth_connections",
    ):
        if name in tables:
            op.drop_table(name)
