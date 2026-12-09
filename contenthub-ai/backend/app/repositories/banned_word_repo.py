from __future__ import annotations

from typing import Any, Protocol

from sqlalchemy import func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.models.banned_word import BannedWord


class BannedWordRepositoryProtocol(Protocol):
    def list_entries(
        self, *, search: str, page: int, page_size: int
    ) -> tuple[list[BannedWord], int]: ...

    def list_active_phrases(self) -> list[str]: ...

    def create(self, *, phrase: str, phrase_hash: str, enabled: bool) -> BannedWord: ...

    def update(self, entry_id: int, changes: dict[str, Any]) -> BannedWord | None: ...

    def delete(self, entry_id: int) -> bool: ...

    def import_missing(self, phrases: dict[str, str]) -> int: ...


class SQLAlchemyBannedWordRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_entries(
        self, *, search: str, page: int, page_size: int
    ) -> tuple[list[BannedWord], int]:
        statement = select(BannedWord)
        if search:
            statement = statement.where(BannedWord.phrase.contains(search, autoescape=True))
        total = self.db.scalar(select(func.count()).select_from(statement.subquery())) or 0
        rows = self.db.scalars(
            statement.order_by(BannedWord.phrase, BannedWord.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return list(rows), total

    def list_active_phrases(self) -> list[str]:
        return list(self.db.scalars(
            select(BannedWord.phrase).where(BannedWord.enabled.is_(True)).order_by(BannedWord.id)
        ).all())

    def create(self, *, phrase: str, phrase_hash: str, enabled: bool) -> BannedWord:
        row = BannedWord(phrase=phrase, phrase_hash=phrase_hash, enabled=enabled)
        self.db.add(row)
        self._commit_unique()
        return row

    def update(self, entry_id: int, changes: dict[str, Any]) -> BannedWord | None:
        row = self.db.get(BannedWord, entry_id, with_for_update=True, populate_existing=True)
        if row is None:
            return None
        for field, value in changes.items():
            setattr(row, field, value)
        self._commit_unique()
        return row

    def delete(self, entry_id: int) -> bool:
        row = self.db.get(BannedWord, entry_id, with_for_update=True, populate_existing=True)
        if row is None:
            return False
        self.db.delete(row)
        self.db.commit()
        return True

    def import_missing(self, phrases: dict[str, str]) -> int:
        if not phrases:
            return 0
        # A concurrent import may add one of these phrases between the lookup and commit.
        for attempt in range(3):
            existing = set(self.db.scalars(
                select(BannedWord.phrase_hash).where(BannedWord.phrase_hash.in_(phrases))
            ).all())
            rows = [
                {"phrase": phrases[key], "phrase_hash": key, "enabled": True}
                for key in sorted(phrases.keys() - existing)
            ]
            try:
                if rows:
                    self.db.execute(insert(BannedWord), rows)
                self.db.commit()
            except IntegrityError as exc:
                self.db.rollback()
                if exc.orig.args[:1] != (1062,):
                    raise
                if attempt == 2:
                    raise ConflictError(
                        "The banned list changed during import. Retry the import."
                    ) from exc
            else:
                return len(rows)
        raise AssertionError("The banned phrase import ended without a result.")

    def _commit_unique(self) -> None:
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            if exc.orig.args[:1] == (1062,):
                raise ConflictError("This word or phrase is already on the banned list.") from exc
            raise
