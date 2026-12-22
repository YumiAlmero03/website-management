"""Add featured_image_enabled toggle to mediums."""

import sqlalchemy as sa
from alembic import op

revision = "20261222_0039"
down_revision = "20261218_0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_cols = {col["name"] for col in inspector.get_columns("mediums")}
    if "featured_image_enabled" not in existing_cols:
        op.add_column(
            "mediums",
            sa.Column(
                "featured_image_enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_cols = {col["name"] for col in inspector.get_columns("mediums")}
    if "featured_image_enabled" in existing_cols:
        op.drop_column("mediums", "featured_image_enabled")
