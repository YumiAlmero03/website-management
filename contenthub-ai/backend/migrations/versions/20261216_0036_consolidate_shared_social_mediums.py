"""Consolidate duplicate social mediums into one shared medium per social platform."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261216_0036"
down_revision = "20261215_0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()

    social_platforms = conn.execute(
        sa.text(
            "SELECT id, name FROM medium_platforms WHERE category = 'social' ORDER BY id ASC"
        )
    ).fetchall()

    for platform_id, _platform_name in social_platforms:
        mediums = conn.execute(
            sa.text(
                "SELECT id FROM mediums "
                "WHERE platform_id = :pid AND is_archived = 0 "
                "ORDER BY is_active DESC, id ASC"
            ),
            {"pid": platform_id},
        ).fetchall()
        if len(mediums) <= 1:
            continue

        primary_id = int(mediums[0][0])
        duplicate_ids = [int(row[0]) for row in mediums[1:]]

        for dup_id in duplicate_ids:
            # 1. Merge website_medium_assignments without duplicating (medium_id, website_id)
            dup_assignments = conn.execute(
                sa.text(
                    "SELECT website_id FROM website_medium_assignments WHERE medium_id = :dup_id"
                ),
                {"dup_id": dup_id},
            ).fetchall()
            for (site_id,) in dup_assignments:
                exists = conn.execute(
                    sa.text(
                        "SELECT 1 FROM website_medium_assignments "
                        "WHERE medium_id = :primary_id AND website_id = :site_id"
                    ),
                    {"primary_id": primary_id, "site_id": site_id},
                ).fetchone()
                if exists is None:
                    conn.execute(
                        sa.text(
                            "INSERT INTO website_medium_assignments (medium_id, website_id) "
                            "VALUES (:primary_id, :site_id)"
                        ),
                        {"primary_id": primary_id, "site_id": site_id},
                    )

            # 2. Repoint social_profiles to the shared primary medium
            conn.execute(
                sa.text(
                    "UPDATE social_profiles SET medium_id = :primary_id "
                    "WHERE medium_id = :dup_id"
                ),
                {"primary_id": primary_id, "dup_id": dup_id},
            )

            # 3. Repoint medium_publication_reservations (avoid duplicate idempotency_key)
            dup_res = conn.execute(
                sa.text(
                    "SELECT id, idempotency_key FROM medium_publication_reservations "
                    "WHERE medium_id = :dup_id"
                ),
                {"dup_id": dup_id},
            ).fetchall()
            for res_id, idem_key in dup_res:
                clash = conn.execute(
                    sa.text(
                        "SELECT id FROM medium_publication_reservations "
                        "WHERE medium_id = :primary_id AND idempotency_key = :k"
                    ),
                    {"primary_id": primary_id, "k": idem_key},
                ).fetchone()
                if clash is None:
                    conn.execute(
                        sa.text(
                            "UPDATE medium_publication_reservations SET medium_id = :primary_id "
                            "WHERE id = :res_id"
                        ),
                        {"primary_id": primary_id, "res_id": res_id},
                    )

            # 4. Merge content_source_medium_assignments without violating unique key
            dup_sources = conn.execute(
                sa.text(
                    "SELECT source_id FROM content_source_medium_assignments "
                    "WHERE medium_id = :dup_id"
                ),
                {"dup_id": dup_id},
            ).fetchall()
            for (src_id,) in dup_sources:
                exists = conn.execute(
                    sa.text(
                        "SELECT 1 FROM content_source_medium_assignments "
                        "WHERE source_id = :src_id AND medium_id = :primary_id"
                    ),
                    {"src_id": src_id, "primary_id": primary_id},
                ).fetchone()
                if exists is None:
                    conn.execute(
                        sa.text(
                            "INSERT INTO content_source_medium_assignments (source_id, medium_id) "
                            "VALUES (:src_id, :primary_id)"
                        ),
                        {"src_id": src_id, "primary_id": primary_id},
                    )

            # 5. Repoint optional nullable history FKs
            for table in (
                "editorial_plans",
                "editorial_topics",
                "article_publication_records",
                "backlink_records",
                "backlink_indexing_jobs",
            ):
                conn.execute(
                    sa.text(
                        f"UPDATE {table} SET medium_id = :primary_id WHERE medium_id = :dup_id"
                    ),
                    {"primary_id": primary_id, "dup_id": dup_id},
                )

            # 6. Non-destructively archive the superseded duplicate medium row
            conn.execute(
                sa.text(
                    "UPDATE mediums SET is_archived = 1, is_active = 0 WHERE id = :dup_id"
                ),
                {"dup_id": dup_id},
            )


def downgrade() -> None:
    # Data consolidation is intentionally non-destructive and irreversible.
    pass
