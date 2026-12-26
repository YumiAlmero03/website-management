"""Widen social profile URL and profile image URL columns for long Meta CDN URLs.

Revision ID: 20261226_0042
Revises: 20261226_0041
Create Date: 2026-12-26 19:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261226_0042"
down_revision = "20261226_0041"
branch_labels = None
depends_on = None

_TARGETS: tuple[tuple[str, str], ...] = (
    ("social_oauth_connections", "profile_image_url"),
    ("social_publishing_accounts", "profile_url"),
    ("social_publishing_accounts", "profile_image_url"),
    ("social_profiles", "profile_url"),
    ("social_profiles", "profile_image_url"),
    ("social_profile_connections", "profile_url"),
)


def _column_length(inspector: sa.Inspector, table: str, column: str) -> int | None:
    if not inspector.has_table(table):
        return None
    for col in inspector.get_columns(table):
        if col["name"] == column:
            return getattr(col.get("type"), "length", None)
    return None


def upgrade() -> None:
    if op.get_context().as_sql:
        for table, column in _TARGETS:
            op.alter_column(
                table,
                column,
                existing_type=sa.String(500),
                type_=sa.String(2048),
                existing_nullable=True,
                nullable=True,
            )
        return

    inspector = sa.inspect(op.get_bind())
    for table, column in _TARGETS:
        length = _column_length(inspector, table, column)
        if length is not None and length < 2048:
            op.alter_column(
                table,
                column,
                existing_type=sa.String(length),
                type_=sa.String(2048),
                existing_nullable=True,
                nullable=True,
            )


def downgrade() -> None:
    # Non-destructive downgrade: keep widened URL columns to avoid truncating stored CDN URLs.
    pass
