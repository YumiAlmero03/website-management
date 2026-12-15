"""Enforce unique website backlink per Manual platform with historical duplicate flagging."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261214_0030"
down_revision = "20261214_0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "backlink_records",
        sa.Column(
            "manual_platform_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "medium_platforms.id",
                name="fk_backlink_rec_manual_platform",
                ondelete="SET NULL",
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "backlink_records",
        sa.Column("manual_platform_slot", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "backlink_records",
        sa.Column(
            "duplicate_review_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )

    conn = op.get_bind()

    # 1. Backfill manual_platform_id for existing rows linked to a Manual medium.
    conn.execute(
        sa.text(
            """
            UPDATE backlink_records br
            JOIN mediums m ON m.id = br.medium_id
            JOIN medium_platforms mp ON mp.id = m.platform_id
            SET br.manual_platform_id = mp.id
            WHERE mp.category = 'manual'
              AND br.manual_platform_id IS NULL
            """
        )
    )

    # 2. Backfill manual_platform_id for unlinked manual records whose platform_key
    # matches an existing non-generic Manual platform (e.g., linktree, magly, email).
    conn.execute(
        sa.text(
            """
            UPDATE backlink_records br
            JOIN medium_platforms mp
              ON mp.category = 'manual'
             AND mp.`key` = br.platform_key
            SET br.manual_platform_id = mp.id
            WHERE br.manual_platform_id IS NULL
              AND br.medium_id IS NULL
              AND br.source_kind IN ('manual', 'medium_manual')
              AND mp.`key` NOT IN ('custom', 'other', 'unclassified')
            """
        )
    )

    # 3. Assign the unique slot to the earliest record per (root_website_id, manual_platform_id)
    # and flag all rows in any historical duplicate group for review without deleting records.
    rows = conn.execute(
        sa.text(
            """
            SELECT id, root_website_id, manual_platform_id
            FROM backlink_records
            WHERE manual_platform_id IS NOT NULL
            ORDER BY root_website_id ASC, manual_platform_id ASC, id ASC
            """
        )
    ).all()

    grouped: dict[tuple[int, int], list[int]] = {}
    for row_id, site_id, platform_id in rows:
        grouped.setdefault((int(site_id), int(platform_id)), []).append(int(row_id))

    for (_site_id, platform_id), ids in grouped.items():
        canonical_id = ids[0]
        is_duplicate_group = len(ids) > 1
        conn.execute(
            sa.text(
                """
                UPDATE backlink_records
                SET manual_platform_slot = :slot,
                    duplicate_review_required = :flagged
                WHERE id = :row_id
                """
            ),
            {
                "slot": platform_id,
                "flagged": 1 if is_duplicate_group else 0,
                "row_id": canonical_id,
            },
        )
        if is_duplicate_group:
            for extra_id in ids[1:]:
                conn.execute(
                    sa.text(
                        """
                        UPDATE backlink_records
                        SET manual_platform_slot = NULL,
                            duplicate_review_required = 1
                        WHERE id = :row_id
                        """
                    ),
                    {"row_id": extra_id},
                )

    op.create_index(
        "ix_backlink_record_manual_platform",
        "backlink_records",
        ["root_website_id", "manual_platform_id"],
    )
    op.create_unique_constraint(
        "uq_backlink_record_site_manual_slot",
        "backlink_records",
        ["root_website_id", "manual_platform_slot"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_backlink_record_site_manual_slot", "backlink_records", type_="unique")
    op.drop_constraint("fk_backlink_rec_manual_platform", "backlink_records", type_="foreignkey")
    op.drop_index("ix_backlink_record_manual_platform", table_name="backlink_records")
    op.drop_column("backlink_records", "duplicate_review_required")
    op.drop_column("backlink_records", "manual_platform_slot")
    op.drop_column("backlink_records", "manual_platform_id")
