from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin


class WordPressOAuthState(TimestampMixin, Base):
    __tablename__ = "wordpress_oauth_states"
    __table_args__ = (
        Index("ix_wordpress_oauth_states_expiry", "status", "expires_at"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", name="fk_wp_oauth_state_user", ondelete="CASCADE"),
        nullable=False,
    )
    medium_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("mediums.id", name="fk_wp_oauth_state_medium", ondelete="CASCADE"),
        nullable=False,
    )
    website_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("websites.id", name="fk_wp_oauth_state_website", ondelete="CASCADE"),
        nullable=False,
    )
    site_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    return_origin: Mapped[str | None] = mapped_column(String(512), nullable=True)
    requested_scopes: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
