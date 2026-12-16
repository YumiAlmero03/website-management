"""Tests for single shared Medium per Social platform across all websites."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.exceptions import ConflictError
from app.models.medium import Medium, MediumPlatform, WebsiteMediumAssignment
from app.repositories.medium_repo import MediumRepository
from app.schemas.medium import MediumCreate
from app.services.mediums import MediumService


class _FakeMediumDb:
    def __init__(
        self,
        platforms: list[MediumPlatform],
        mediums: list[Medium] | None = None,
        assignments: list[WebsiteMediumAssignment] | None = None,
    ) -> None:
        self.platforms = list(platforms)
        self.mediums = list(mediums or [])
        self.assignments = list(assignments or [])
        self._next_id = max((m.id or 0 for m in self.mediums), default=0) + 1

    def add(self, obj: Any) -> None:
        if isinstance(obj, Medium):
            if getattr(obj, "id", None) is None:
                obj.id = self._next_id
                self._next_id += 1
            self.mediums.append(obj)
        elif isinstance(obj, WebsiteMediumAssignment):
            self.assignments.append(obj)

    def flush(self) -> None:
        pass

    def commit(self) -> None:
        pass


def test_social_legacy_profile_reuses_single_shared_medium_for_all_websites(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fb = MediumPlatform(
        id=8, key="facebook", name="Facebook", category="social", is_active=True
    )
    ig = MediumPlatform(
        id=9, key="instagram", name="Instagram", category="social", is_active=True
    )
    telegraph = MediumPlatform(
        id=2, key="telegraph", name="Telegraph", category="editorial", is_active=True
    )
    existing_fb = Medium(
        id=1,
        platform_id=8,
        account_name="Facebook",
        is_active=True,
        is_archived=False,
        random_posts_per_day=2,
        ai_instructions="Use engaging hooks.",
    )
    db = _FakeMediumDb(
        [fb, ig, telegraph],
        mediums=[existing_fb],
        assignments=[WebsiteMediumAssignment(medium_id=1, website_id=1)],
    )
    repo = MediumRepository(db)  # type: ignore[arg-type]

    monkeypatch.setattr(
        repo,
        "platform_by_key",
        lambda category, key: next(
            (p for p in db.platforms if p.category == category and p.key == key), None
        ),
    )
    monkeypatch.setattr(
        repo,
        "existing_social_medium",
        lambda pid, *, exclude_id=None, lock=False: next(
            (
                m
                for m in db.mediums
                if m.platform_id == pid and not m.is_archived and m.id != exclude_id
            ),
            None,
        ),
    )
    monkeypatch.setattr(
        repo,
        "assignment",
        lambda mid, wid, *, lock=False: next(
            (a for a in db.assignments if a.medium_id == mid and a.website_id == wid), None
        ),
    )

    # 1. Connecting Website #2's Facebook MUST reuse existing Medium #1 (NO duplicate!)
    reused_fb = repo.create_for_legacy_profile(
        category="social",
        platform_key="facebook",
        account_name="Bygame Facebook Page",
        profile_url="https://facebook.com/bygame",
        website_id=2,
    )
    assert reused_fb.id == 1
    assert reused_fb.account_name == "Facebook"
    assert reused_fb.ai_instructions == "Use engaging hooks."
    assert len([m for m in db.mediums if m.platform_id == 8]) == 1
    assert {a.website_id for a in db.assignments if a.medium_id == 1} == {1, 2}

    # 2. Connecting Instagram for Website #1 creates ONE shared "Instagram" medium,
    #    and Website #2 reuses that exact same Instagram medium!
    ig_first = repo.create_for_legacy_profile(
        category="social",
        platform_key="instagram",
        account_name="Jade IG",
        profile_url="https://instagram.com/jade",
        website_id=1,
    )
    assert ig_first.account_name == "Instagram"
    ig_second = repo.create_for_legacy_profile(
        category="social",
        platform_key="instagram",
        account_name="Bygame IG",
        profile_url="https://instagram.com/bygame",
        website_id=2,
    )
    assert ig_second.id == ig_first.id
    assert len([m for m in db.mediums if m.platform_id == 9]) == 1
    assert {a.website_id for a in db.assignments if a.medium_id == ig_first.id} == {1, 2}

    # 3. Editorial mediums (Telegraph) still allow multiple distinct accounts!
    tg1 = repo.create_for_legacy_profile(
        category="editorial",
        platform_key="telegraph",
        account_name="Telegraph Account A",
        profile_url="https://telegra.ph",
        website_id=1,
    )
    tg2 = repo.create_for_legacy_profile(
        category="editorial",
        platform_key="telegraph",
        account_name="Telegraph Account B",
        profile_url="https://telegra.ph",
        website_id=2,
    )
    assert tg1.id != tg2.id


def test_medium_service_blocks_duplicate_social_medium_creation() -> None:
    fb = MediumPlatform(
        id=8, key="facebook", name="Facebook", category="social", is_active=True
    )
    existing_fb = Medium(id=1, platform_id=8, account_name="Facebook", is_active=True)

    service = MediumService(
        db=SimpleNamespace(add=lambda _o: None, commit=lambda: None),  # type: ignore[arg-type]
    )
    service.repo = SimpleNamespace(
        platform=lambda pid, **_kw: fb if pid == 8 else None,
        existing_social_medium=lambda pid, **_kw: existing_fb if pid == 8 else None,
    )  # type: ignore[assignment]

    with pytest.raises(ConflictError, match="shared Facebook medium already exists"):
        service.create_medium(MediumCreate(platform_id=8, account_name="Second Facebook"))


def test_shared_social_medium_applies_limits_per_website_independently() -> None:
    fb_medium = Medium(
        id=1,
        platform_id=8,
        account_name="Facebook",
        is_active=True,
        random_posts_per_day=1,
    )
    service = MediumService(
        db=SimpleNamespace(),  # type: ignore[arg-type]
    )
    booked_at = datetime(2026, 12, 16, 2, 0, tzinfo=UTC).replace(tzinfo=None)
    # Website 1 already used its 1/day Facebook random post quota
    rows = [("random_post", "published", booked_at, 1)]

    # Website 1 hits its daily limit on the shared Facebook medium
    with pytest.raises(ConflictError, match="daily random post limit reached"):
        service._ensure_quota_available(
            medium=fb_medium,
            platform_category="social",
            allocation=None,
            website_id=1,
            post_type="random_post",
            day=date(2026, 12, 16),
            rows=rows,
        )

    # Website 2 still has its own independent 1/day quota on the shared Facebook medium!
    service._ensure_quota_available(
        medium=fb_medium,
        platform_category="social",
        allocation=None,
        website_id=2,
        post_type="random_post",
        day=date(2026, 12, 16),
        rows=rows,
    )
