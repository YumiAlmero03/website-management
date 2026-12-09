from __future__ import annotations

from hashlib import sha256

from app.core.exceptions import NotFoundError, ValidationAppError
from app.repositories.banned_word_repo import BannedWordRepositoryProtocol
from app.schemas.banned_word import (
    BannedWordCreateRequest,
    BannedWordImportResponse,
    BannedWordListResponse,
    BannedWordResponse,
    BannedWordUpdateRequest,
)
from app.schemas.common import PaginationMeta
from app.services.ai.banned_word_matching import banned_phrase_key, normalize_banned_phrase


def _validated_phrase(raw: str) -> str:
    phrase = normalize_banned_phrase(raw)
    if not phrase:
        raise ValidationAppError("Enter a word or phrase.")
    if len(phrase) > 255:
        raise ValidationAppError("Each banned word or phrase must be 255 characters or fewer.")
    return phrase


def _phrase_hash(phrase: str) -> str:
    return sha256(banned_phrase_key(phrase).encode()).hexdigest()


class BannedWordService:
    def __init__(self, repository: BannedWordRepositoryProtocol) -> None:
        self.repository = repository

    def list_entries(self, *, search: str, page: int, page_size: int) -> BannedWordListResponse:
        rows, total = self.repository.list_entries(
            search=normalize_banned_phrase(search), page=page, page_size=page_size
        )
        return BannedWordListResponse(
            items=[BannedWordResponse.model_validate(row) for row in rows],
            meta=PaginationMeta(
                page=page,
                page_size=page_size,
                total_items=total,
                total_pages=(total + page_size - 1) // page_size,
            ),
        )

    def create(self, request: BannedWordCreateRequest) -> BannedWordResponse:
        phrase = _validated_phrase(request.phrase)
        row = self.repository.create(
            phrase=phrase, phrase_hash=_phrase_hash(phrase), enabled=request.enabled
        )
        return BannedWordResponse.model_validate(row)

    def update(self, entry_id: int, request: BannedWordUpdateRequest) -> BannedWordResponse:
        changes = request.model_dump(exclude_unset=True)
        if request.phrase is not None:
            phrase = _validated_phrase(request.phrase)
            changes.update(phrase=phrase, phrase_hash=_phrase_hash(phrase))
        row = self.repository.update(entry_id, changes)
        if row is None:
            raise NotFoundError("Banned word or phrase was not found.")
        return BannedWordResponse.model_validate(row)

    def delete(self, entry_id: int) -> None:
        if not self.repository.delete(entry_id):
            raise NotFoundError("Banned word or phrase was not found.")

    def import_text(self, text: str) -> BannedWordImportResponse:
        entries: dict[str, str] = {}
        count = 0
        for number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                phrase = _validated_phrase(line)
            except ValidationAppError as exc:
                raise ValidationAppError(f"Line {number}. {exc.detail}") from exc
            entries.setdefault(_phrase_hash(phrase), phrase)
            count += 1
        if not entries:
            raise ValidationAppError("Enter one word or phrase per line.")
        added = self.repository.import_missing(entries)
        return BannedWordImportResponse(added=added, skipped=count - added)
