"""Add website daily Google submission schedule fields and content submission timestamp."""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0019"
down_revision = "20261203_0018"
branch_labels = None
depends_on = None


def _column_names(table: str) -> set[str] | None:
    if op.get_context().as_sql:
        return None
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    website_columns = _column_names("websites") or set()
    website_specs = [
        (
            "google_index_auto_submit",
            sa.Column(
                "google_index_auto_submit",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        ),
        (
            "google_index_submit_hour",
            sa.Column(
                "google_index_submit_hour",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("11"),
            ),
        ),
        (
            "google_index_submit_minute",
            sa.Column(
                "google_index_submit_minute",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            ),
        ),
        (
            "google_index_daily_limit",
            sa.Column(
                "google_index_daily_limit",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("200"),
            ),
        ),
        (
            "google_index_submit_sitemap",
            sa.Column(
                "google_index_submit_sitemap",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            ),
        ),
        (
            "google_index_last_submitted_at",
            sa.Column("google_index_last_submitted_at", sa.DateTime(), nullable=True),
        ),
        (
            "google_index_last_submit_summary_json",
            sa.Column("google_index_last_submit_summary_json", sa.JSON(), nullable=True),
        ),
    ]
    for name, column in website_specs:
        if name not in website_columns:
            op.add_column("websites", column)

    content_columns = _column_names("website_contents") or set()
    if "google_index_last_submitted_at" not in content_columns:
        op.add_column(
            "website_contents",
            sa.Column("google_index_last_submitted_at", sa.DateTime(), nullable=True),
        )


def downgrade() -> None:
    content_columns = _column_names("website_contents")
    if content_columns is None or "google_index_last_submitted_at" in content_columns:
        op.drop_column("website_contents", "google_index_last_submitted_at")

    website_columns = _column_names("websites")
    for name in (
        "google_index_last_submit_summary_json",
        "google_index_last_submitted_at",
        "google_index_submit_sitemap",
        "google_index_daily_limit",
        "google_index_submit_minute",
        "google_index_submit_hour",
        "google_index_auto_submit",
    ):
        if website_columns is None or name in website_columns:
            op.drop_column("websites", name)
