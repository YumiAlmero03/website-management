from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.dependencies import get_banned_word_service
from app.core.exceptions import ConflictError
from app.models.banned_word import BannedWord
from app.models.base import utc_now_naive
from app.services.banned_word_service import BannedWordService

BANNED_WORDS = "/api/v1/settings/banned-words"


class _MemoryBannedWordRepository:
    def __init__(self) -> None:
        self.entries: dict[int, BannedWord] = {}
        self.next_id = 1

    def list_entries(
        self, *, search: str, page: int, page_size: int
    ) -> tuple[list[BannedWord], int]:
        matches = sorted(
            (row for row in self.entries.values() if search.casefold() in row.phrase.casefold()),
            key=lambda row: row.phrase.casefold(),
        )
        offset = (page - 1) * page_size
        return matches[offset:offset + page_size], len(matches)

    def list_active_phrases(self) -> list[str]:
        return [row.phrase for row in self.entries.values() if row.enabled]

    def create(self, *, phrase: str, phrase_hash: str, enabled: bool) -> BannedWord:
        if any(row.phrase_hash == phrase_hash for row in self.entries.values()):
            raise ConflictError("This word or phrase is already on the banned list.")
        row = BannedWord(
            id=self.next_id,
            phrase=phrase,
            phrase_hash=phrase_hash,
            enabled=enabled,
            created_at=utc_now_naive(),
            updated_at=utc_now_naive(),
        )
        self.entries[row.id] = row
        self.next_id += 1
        return row

    def update(self, entry_id: int, changes: dict[str, Any]) -> BannedWord | None:
        row = self.entries.get(entry_id)
        if row is None:
            return None
        if any(
            item.id != entry_id and item.phrase_hash == changes.get("phrase_hash")
            for item in self.entries.values()
        ):
            raise ConflictError("This word or phrase is already on the banned list.")
        for field, value in changes.items():
            setattr(row, field, value)
        return row

    def delete(self, entry_id: int) -> bool:
        return self.entries.pop(entry_id, None) is not None

    def import_missing(self, phrases: dict[str, str]) -> int:
        missing = phrases.keys() - {row.phrase_hash for row in self.entries.values()}
        for key in missing:
            self.create(phrase=phrases[key], phrase_hash=key, enabled=True)
        return len(missing)


def test_banned_word_management_requires_admin_and_csrf(
    app: FastAPI, auth_client: tuple[TestClient, str],
) -> None:
    repository = _MemoryBannedWordRepository()
    app.dependency_overrides[get_banned_word_service] = lambda: BannedWordService(repository)
    with TestClient(app) as anonymous:
        assert anonymous.get(BANNED_WORDS).status_code == 401
    admin, csrf = auth_client
    assert admin.post(BANNED_WORDS, json={"phrase": "Never publish"}).status_code == 403

    headers = {"X-CSRF-Token": csrf}
    created = admin.post(BANNED_WORDS, headers=headers, json={"phrase": "  Never\t publish  "})
    assert created.status_code == 201
    entry = created.json()
    assert entry["phrase"] == "Never publish"
    assert entry["enabled"] is True

    reread = admin.get(BANNED_WORDS, params={"search": "never   PUBLISH", "page_size": 1})
    assert reread.json() == {
        "items": [entry], "meta": {"page": 1, "page_size": 1, "total_items": 1, "total_pages": 1},
    }
    path = f"{BANNED_WORDS}/{entry['id']}"
    assert admin.patch(path, json={"enabled": False}).status_code == 403
    disabled = admin.patch(path, headers=headers, json={"enabled": False})
    assert disabled.json()["enabled"] is False
    assert repository.list_active_phrases() == []
    duplicate = admin.post(BANNED_WORDS, headers=headers, json={"phrase": "NEVER publish"})
    assert duplicate.status_code == 409

    updated = admin.patch(
        path, headers=headers, json={"phrase": "  Use caution  ", "enabled": True},
    )
    assert updated.status_code == 200
    assert repository.list_active_phrases() == ["Use caution"]
    assert admin.patch(path, headers=headers, json={}).status_code == 422
    assert admin.delete(path).status_code == 403
    assert admin.delete(path, headers=headers).status_code == 204
    assert admin.delete(path, headers=headers).status_code == 404
    assert admin.get(BANNED_WORDS).json()["items"] == []


def test_bulk_banned_word_import_skips_existing_or_normalized_duplicates(
    app: FastAPI, auth_client: tuple[TestClient, str],
) -> None:
    repository = _MemoryBannedWordRepository()
    app.dependency_overrides[get_banned_word_service] = lambda: BannedWordService(repository)
    client, csrf = auth_client
    headers = {"X-CSRF-Token": csrf}
    created = client.post(BANNED_WORDS, headers=headers, json={"phrase": "Café", "enabled": False})
    assert created.status_code == 201
    data = {"text": "  CAFE\u0301\r\nOnly   once\nONLY ONCE\n\nWin big\n"}
    assert client.post(f"{BANNED_WORDS}/import", json=data).status_code == 403
    imported = client.post(f"{BANNED_WORDS}/import", headers=headers, json=data)
    assert imported.json() == {"added": 2, "skipped": 2}
    assert {row.phrase for row in repository.entries.values()} == {"Café", "Only once", "Win big"}
    assert "Café" not in repository.list_active_phrases()

    invalid = client.post(
        f"{BANNED_WORDS}/import", headers=headers, json={"text": f"Candidate\n{'x' * 256}"},
    )
    assert invalid.status_code == 422
    assert "Line 2" in invalid.json()["detail"]
    assert "Candidate" not in repository.list_active_phrases()
