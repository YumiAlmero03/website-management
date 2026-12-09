from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MYSQL_TABLE_ARGS, Base, TimestampMixin


class BannedWord(TimestampMixin, Base):
    __tablename__ = "banned_words"
    __table_args__ = (
        UniqueConstraint("phrase_hash", name="uq_banned_words_phrase_hash"),
        Index("ix_banned_words_enabled_id", "enabled", "id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    phrase: Mapped[str] = mapped_column(String(255), nullable=False)
    phrase_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
