"""Add return_origin to wordpress_oauth_states for same-origin callback completion."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261214_0031"
down_revision = "20261214_0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "wordpress_oauth_states",
        sa.Column("return_origin", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("wordpress_oauth_states", "return_origin")
