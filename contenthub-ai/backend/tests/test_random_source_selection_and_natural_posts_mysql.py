"""Tests for real content-source item selection and natural human-like weekly plan posts."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import create_mysql_engine
from app.models.ai_provider import AiProvider
from app.models.base import utc_now_naive
from app.models.content_source import (
    ContentSource,
    ContentSourceItem,
    ContentSourceMedium,
    SportsScheduleItem,
)
from app.models.editorial import EditorialPlan, EditorialTopic
from app.models.medium import Medium, MediumPlatform, MediumReservation, WebsiteMediumAssignment
from app.models.platform import Platform
from app.models.social_post import SocialPost, SocialPostRevision
from app.models.social_profile import SocialProfile
from app.models.website import Website
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.repositories.content_repo import SQLAlchemyContentRepository
from app.repositories.editorial_repo import SQLAlchemyEditorialRepository
from app.repositories.keyword_approval_repo import SQLAlchemyKeywordApprovalRepository
from app.repositories.website_repo import SQLAlchemyWebsiteRepository
from app.schemas.medium import MediumCreate
from app.services.ai.localai import LocalAiProvider, LocalAiRandomTopicItem
from app.services.content_source import ContentSourceService
from app.services.content_source_extract import extract_feed, extract_sports, extract_website
from app.services.editorial.editorial_service import EditorialService
from app.services.editorial.random_post_copy import (
    interleave_source_items,
    natural_item_fallback,
)
from app.services.medium_scheduling import MANILA, calendar_period_window
from app.services.mediums import MediumService
from app.services.scanner.security import FetchedResponse, SafeHttpFetcher
from tests.test_phase6_1_editorial_mysql import _get_isolated_test_url


def test_extract_website_parses_news_cards_and_skips_geo_block_stubs() -> None:
    news_url = "https://www.pragmaticplay.com/en/news/"
    news_html = """
    <html><head><title>Pragmatic Play | News</title></head><body>
      <main>
        <div class="news__box-white"
             onclick="hrefTo('https://www.pragmaticplay.com/en/news/big-bass-cluster-catch/')">
          <h3>PRAGMATIC PLAY REINVENTS A CLASSIC IN BIG BASS CLUSTER CATCH</h3>
          <p>Bringing a fresh twist to its award-winning fishing franchise.</p>
        </div>
        <div class="news__box-white"
             onclick="hrefTo('https://www.pragmaticplay.com/en/news/sweet-bonanza-xmas-2500/')">
          <h3>PRAGMATIC PLAY CELEBRATES THE SEASON WITH SWEET BONANZA XMAS 2500</h3>
          <p>Spreading holiday magic with multipliers across the reels.</p>
        </div>
      </main>
    </body></html>
    """
    resp = FetchedResponse(
        news_url, news_url, 200, {"content-type": "text/html"}, news_html.encode()
    )
    items = extract_website(resp)
    assert len(items) == 2
    assert items[0].source_url == "https://www.pragmaticplay.com/en/news/big-bass-cluster-catch/"
    assert "BIG BASS CLUSTER CATCH" in items[0].title
    assert "fishing franchise" in items[0].extracted_text

    blocked_resp = FetchedResponse(
        "https://games.evolution.com/all-games/",
        "https://games.evolution.com/blocked-jurisdiction/",
        200,
        {"content-type": "text/html"},
        b"<html><head><title>Site Unavailable</title></head>"
        b"<body><h1>Site Unavailable</h1></body></html>",
    )
    assert extract_website(blocked_resp) == []


def test_interleave_prioritizes_fresh_items_across_sources_and_formats_natural_copy() -> None:
    pba_src = SimpleNamespace(id=1, name="PBA Official Schedule", source_type="sports_schedule")
    pcg_src = SimpleNamespace(id=6, name="PC Gamer News", source_type="rss_feed")
    items = [
        SimpleNamespace(
            id=101,
            source_id=6,
            title="Arkham Horror Digital Edition Announced",
            summary="Card for card tabletop adaptation.",
            extracted_text="",
            source_url="https://www.pcgamer.com/arkham/",
        ),
        SimpleNamespace(
            id=102,
            source_id=6,
            title="Best Co-op RPGs of the Year",
            summary="Top cooperative games to play with friends.",
            extracted_text="",
            source_url="https://www.pcgamer.com/coop/",
        ),
        SimpleNamespace(
            id=201,
            source_id=1,
            title="BARANGAY GINEBRA SAN MIGUEL vs TNT TROPANG 5G",
            summary="",
            extracted_text=(
                "Sport: Basketball\nLeague: PBA\n"
                "Source lists Wed, Dec 09 05:15 PM; year is not published by source\n"
                "Venue: Ynares Center - Antipolo"
            ),
            source_url="https://www.pba.ph/schedule",
        ),
    ]
    ordered = interleave_source_items(items, {1: pba_src, 6: pcg_src}, seed_offset=0)
    # Round-robin starts with sports_schedule (PBA) then rss_feed (PC Gamer)
    assert [it.id for it in ordered] == [201, 101, 102]
    social_med = SimpleNamespace(category="social")
    pba_copy = natural_item_fallback(ordered[0], pba_src, social_med, index=0)
    assert "Ginebra" in pba_copy["caption"] and "TNT" in pba_copy["caption"]
    assert "React" in pba_copy["caption"] and "\n\n" in pba_copy["caption"]
    assert "#Ginebra" in pba_copy["hashtags"] and "#TNT" in pba_copy["hashtags"]


def test_content_source_guardian_allows_warning_and_defers_critical(
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = ContentSourceService(SimpleNamespace(), test_settings)
    monkeypatch.setattr(
        "app.services.content_source.SQLAlchemySettingsRepository",
        lambda _db: SimpleNamespace(list_all=lambda: []),
    )
    monkeypatch.setattr(
        "app.services.content_source.HealthService.get_system_resources",
        lambda *_, **__: SimpleNamespace(guardian_status="warning"),
    )
    assert service._resources_ready() is True

    monkeypatch.setattr(
        "app.services.content_source.HealthService.get_system_resources",
        lambda *_, **__: SimpleNamespace(guardian_status="critical"),
    )
    assert service._resources_ready() is False


@pytest.mark.mysql
def test_random_content_sources_are_limited_to_assigned_mediums() -> None:
    settings, url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=url)
    label = uuid4().hex[:8]
    with Session(engine) as db:
        site = Website(
            name=f"Source assignment {label}",
            brand_name=f"Source assignment {label}",
            domain=f"{label}.example.test",
        )
        facebook_platform = MediumPlatform(
            category="social", key=f"fb-{label}", name="Facebook"
        )
        wordpress_platform = MediumPlatform(
            category="editorial", key=f"wp-{label}", name="WordPress"
        )
        db.add_all([site, facebook_platform, wordpress_platform])
        db.flush()

        facebook = Medium(platform_id=facebook_platform.id, account_name="PBA FB")
        wordpress = Medium(platform_id=wordpress_platform.id, account_name="WordPress")
        pba_source = ContentSource(
            name="PBA Official Schedule",
            source_type="sports_schedule",
            usage_modes=["use_reference", "extract_schedule"],
        )
        evolution_source = ContentSource(
            name="Evolution",
            source_type="website_page",
            usage_modes=["generate_ideas"],
        )
        global_source = ContentSource(
            name="Unassigned source",
            source_type="news_feed",
            usage_modes=["generate_ideas"],
        )
        db.add_all([facebook, wordpress, pba_source, evolution_source, global_source])
        db.flush()
        db.add_all(
            [
                ContentSourceMedium(source_id=pba_source.id, medium_id=facebook.id),
                ContentSourceMedium(source_id=evolution_source.id, medium_id=wordpress.id),
            ]
        )
        db.flush()

        repo = SQLAlchemyEditorialRepository(db)
        assert {source.name for source in repo.medium_sources(site.id, facebook.id)} == {
            "PBA Official Schedule",
            "Unassigned source",
        }
        assert {source.name for source in repo.medium_sources(site.id, wordpress.id)} == {
            "Evolution",
            "Unassigned source",
        }
        db.rollback()
    engine.dispose()


@pytest.mark.mysql
def test_random_weekly_plan_picks_real_pba_schedule_and_pcgamer_rss_with_natural_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, url = _get_isolated_test_url()
    engine = create_mysql_engine(settings=settings, url_override=url)
    label = uuid4().hex[:8]
    website_id: int | None = None
    medium_ids: list[int] = []
    source_ids: list[int] = []
    provider_id: int | None = None

    arkham_url = (
        "https://www.pcgamer.com/games/card-games/"
        "co-op-card-game-arkham-horror-is-getting-a-digital-edition/"
    )
    arkham_title = (
        "Co-op card game Arkham Horror is getting a digital edition that "
        "'fully implements the award-winning tabletop game, card for card and ruling for ruling'"
    )

    pba_html = """
    <div class="schedule-week">
      <div class="schedule-day">
        <h2>Wed, Dec 09</h2>
        <div class="schedule-time-venue">
          <p>05:15 PM</p>
          <p>Ynares Center - Antipolo</p>
        </div>
        <div class="schedule-teams">
          <div class="schedule-team"><p>BARANGAY GINEBRA SAN MIGUEL</p></div>
          <div class="schedule-team"><p>TNT TROPANG 5G</p></div>
        </div>
      </div>
    </div>
    """
    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>PC Gamer</title>
      <item>
        <title>{arkham_title}</title>
        <link>{arkham_url}</link>
        <guid>{arkham_url}</guid>
        <description>Fans of cooperative Lovecraftian deckbuilders can play the faithful
        digital adaptation of Arkham Horror: The Card Game in solo or co-op.</description>
      </item>
    </channel></rss>
    """

    captured_localai: list[dict[str, object]] = []

    def _fake_localai_random(self, **kwargs):
        captured_localai.append(kwargs)
        prompt = str(kwargs.get("user_prompt") or "")
        p_upper = prompt.upper()
        matched: list[tuple[int, LocalAiRandomTopicItem]] = []
        ginebra_pos = p_upper.find("GINEBRA")
        if ginebra_pos != -1:
            matched.append(
                (
                    ginebra_pos,
                    LocalAiRandomTopicItem(
                        title="PBA Showdown: Barangay Ginebra vs TNT Tropang 5G",
                        caption=(
                            "Basketball fans, circle Wed, Dec 09 at 05:15 PM! Barangay Ginebra San "
                            "Miguel and TNT Tropang 5G meet at Ynares Center - Antipolo.\n\n"
                            "Whenever these two powerhouse rosters collide, every fourth-quarter "
                            "possession feels like a playoff game. Who takes control late?\n\n"
                            "Drop your score prediction below!\n\n"
                            "React ❤️ for Team #Ginebra\n"
                            "React 👍 for Team #TNT"
                        ),
                        angle="PBA matchup fan preview and community poll",
                        hashtags=["#PBA", "#Ginebra", "#TNT"],
                    ),
                )
            )
        arkham_pos = p_upper.find("ARKHAM HORROR")
        if arkham_pos != -1:
            matched.append(
                (
                    arkham_pos,
                    LocalAiRandomTopicItem(
                        title="Arkham Horror's Card-for-Card Digital Edition Is Finally Happening",
                        caption=(
                            "Card game fans, this one is huge — Arkham Horror is getting a full "
                            "digital edition built card for card and ruling for ruling.\n\n"
                            "No more spending half an hour shuffling encounter decks just to get "
                            "wiped out on scenario two! Are you jumping into solo runs or "
                            "recruiting your tabletop squad online?\n\n"
                            "Tell us your go-to investigator in the comments!"
                        ),
                        angle="Tabletop-to-digital gaming community hype",
                        hashtags=["#ArkhamHorror", "#CardGames", "#PCGaming"],
                    ),
                )
            )
        matched.sort(key=lambda pair: pair[0])
        return [item for _, item in matched]

    monkeypatch.setattr(LocalAiProvider, "generate_random_topics", _fake_localai_random)
    # Prevent live outbound fetches during the isolated test run
    monkeypatch.setattr(
        EditorialService, "_refresh_due_content_sources_best_effort", lambda *_a, **_kw: None
    )

    with Session(engine, expire_on_commit=False) as db:
        fetcher = SafeHttpFetcher(settings=settings)
        try:
            site = Website(
                name=f"site-{label}",
                brand_name=f"SiteBrand-{label}",
                domain=f"site-{label}.example.test",
                status="active",
            )
            db.add(site)
            db.flush()
            website_id = site.id

            pba_src = ContentSource(
                name=f"PBA Schedule {label}",
                source_type="sports_schedule",
                source_url="https://www.pba.ph/schedule",
                usage_modes=["use_reference"],
                instructions="Preview upcoming PBA matchups.",
                is_active=True,
            )
            pcg_src = ContentSource(
                name=f"PC Gamer RSS {label}",
                source_type="rss_feed",
                source_url="https://www.pcgamer.com/rss/",
                usage_modes=["use_reference"],
                instructions="Share exciting PC gaming news.",
                is_active=True,
            )
            db.add_all([pba_src, pcg_src])
            db.flush()
            source_ids.extend([pba_src.id, pcg_src.id])

            now = utc_now_naive()
            cs_service = ContentSourceService(db, settings)
            pba_matches = extract_sports(
                FetchedResponse(
                    "https://www.pba.ph/schedule",
                    "https://www.pba.ph/schedule",
                    200,
                    {"content-type": "text/html"},
                    pba_html.encode(),
                )
            )
            assert len(pba_matches) == 1
            cs_service._upsert_match(pba_src.id, pba_matches[0], method="http_schedule", now=now)
            db.flush()
            editorial_repo = SQLAlchemyEditorialRepository(db)
            assert not editorial_repo.available_source_items(
                [pba_src.id], 0, now - timedelta(days=30), publication_at=now
            )
            # Confirm the year, time and status before planning any preview.
            confirmed = replace(
                pba_matches[0],
                starts_at=(now + timedelta(days=21)).replace(tzinfo=UTC),
                status="scheduled",
                reported_date=None,
                reported_time=None,
            )
            cs_service._upsert_match(pba_src.id, confirmed, method="manual", now=now)

            rss_items = extract_feed(
                FetchedResponse(
                    "https://www.pcgamer.com/rss/",
                    "https://www.pcgamer.com/rss/",
                    200,
                    {"content-type": "application/xml"},
                    rss_xml.encode(),
                )
            )
            assert len(rss_items) == 1
            cs_service._upsert_item(pcg_src.id, rss_items[0], now=now)

            provider = AiProvider(
                name=f"localai-{label}",
                provider_type="localai",
                base_url="http://127.0.0.1:8081/v1",
                selected_model="qwen3.8-9b-q4",
                is_active=True,
                is_default=True,
                generation_enabled=True,
                max_output_tokens=1500,
            )
            db.add(provider)
            db.flush()
            provider_id = provider.id

            fb_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "social", MediumPlatform.key == "facebook"
                )
            )
            tg_plat = db.scalar(
                select(MediumPlatform).where(
                    MediumPlatform.category == "editorial", MediumPlatform.key == "telegraph"
                )
            )
            fb_native = db.scalar(select(Platform).where(Platform.platform_key == "facebook"))
            assert fb_plat is not None and tg_plat is not None and fb_native is not None

            medium_service = MediumService(db)
            fb_med = medium_service.create_medium(
                MediumCreate(
                    platform_id=fb_plat.id,
                    account_name=f"Community FB {label}",
                    ai_instructions="Friendly conversational fan posts",
                    backlink_post_count=0,
                    backlink_post_frequency="weekly",
                    random_post_count=2,
                    random_post_frequency="weekly",
                )
            )
            tg_med = medium_service.create_medium(
                MediumCreate(
                    platform_id=tg_plat.id,
                    account_name=f"Editorial TG {label}",
                    ai_instructions="Engaging human editorial pieces",
                    backlink_post_count=0,
                    backlink_post_frequency="weekly",
                    random_post_count=2,
                    random_post_frequency="weekly",
                )
            )
            medium_ids.extend([fb_med.id, tg_med.id])
            db.add(
                SocialProfile(
                    website_id=site.id,
                    platform_id=fb_native.id,
                    medium_id=fb_med.id,
                    profile_name=f"Community FB {label}",
                    publishing_method="manual",
                    is_active=True,
                    generation_enabled=True,
                )
            )
            db.commit()

            avail = editorial_repo.available_source_items(
                source_ids, tg_med.id, now - timedelta(days=30), publication_at=now
            )
            assert len(avail) == 2
            assert any("GINEBRA" in it.title and "TNT" in it.title for it in avail)
            assert any("Arkham Horror" in it.title for it in avail)

            ed_service = EditorialService(
                settings=settings,
                website_repo=SQLAlchemyWebsiteRepository(db),
                content_repo=SQLAlchemyContentRepository(db),
                keyword_repo=SQLAlchemyKeywordApprovalRepository(db),
                editorial_repo=editorial_repo,
                fetcher=fetcher,
                medium_service=medium_service,
                ai_repo=SQLAlchemyAiRepository(db),
            )

            base_mon, _ = calendar_period_window(
                datetime.now(MANILA).date() + timedelta(days=7), "weekly"
            )
            res = ed_service.generate_weekly_plan(
                starts_at=base_mon.replace(tzinfo=UTC),
                ends_at=(base_mon + timedelta(days=7) - timedelta(seconds=1)).replace(tzinfo=UTC),
                website_id=site.id,
                user_id=None,
            )
            assert res["editorial_random_created"] == 2
            assert res["social_random_created"] == 2
            assert captured_localai
            # Strict JSON schema was passed to LocalAI
            assert captured_localai[0].get("json_schema") is not None

            # Editorial topics picked BOTH real items (PBA match & Arkham Horror) via source_item_id
            ed_topics = list(
                db.scalars(
                    select(EditorialTopic).where(
                        EditorialTopic.medium_id == tg_med.id,
                        EditorialTopic.post_type == "random_post",
                    )
                )
            )
            assert len(ed_topics) == 2
            assert all(t.source_item_id is not None for t in ed_topics)
            assert any(
                "Ginebra" in t.title or "TNT" in t.title for t in ed_topics
            )
            assert any("Arkham Horror" in t.title for t in ed_topics)
            # PBA topic passes topic_reference_is_current for article generation
            pba_topic = next(t for t in ed_topics if t.content_source_id == pba_src.id)
            assert editorial_repo.topic_reference_is_current(pba_topic) is True

            # Social posts picked BOTH real items with natural multi-paragraph copy,
            # stayed classified as Random (no website_content_id/source_url), and
            # did not duplicate #Ginebra / #TNT already present in the caption.
            social_posts = list(
                db.scalars(
                    select(SocialPost).where(SocialPost.website_id == site.id)
                )
            )
            assert len(social_posts) == 2
            assert all(
                p.website_content_id is None
                and p.source_url is None
                and p.target_url_with_utm is None
                for p in social_posts
            )
            pba_social = next(p for p in social_posts if "Ginebra" in p.caption)
            ark_social = next(p for p in social_posts if "Arkham Horror" in p.caption)
            assert "\n\n" in pba_social.caption and "React" in pba_social.caption
            assert pba_social.assembled_content.count("#Ginebra") == 1
            assert pba_social.assembled_content.count("#TNT") == 1
            assert "#PBA" in pba_social.assembled_content
            assert "\n\n" in ark_social.caption
            assert "#ArkhamHorror" in ark_social.assembled_content

            # Verify natural offline fallback when LocalAI returns []
            monkeypatch.setattr(LocalAiProvider, "generate_random_topics", lambda *_a, **_kw: [])
            offline_cands = ed_service._gather_random_candidates(
                site.id, None, SimpleNamespace(
                    id=0, category="social", ai_instructions=None, notes=None,
                ), 2, {}, week_tag="2026-W51", publication_at=base_mon,
            )
            assert len(offline_cands) == 2
            pba_cand = next(c for c in offline_cands if c["content_source_id"] == pba_src.id)
            ark_cand = next(c for c in offline_cands if c["content_source_id"] == pcg_src.id)
            assert "Discussion:" not in pba_cand["title"]
            assert "— referenced from" not in pba_cand["caption"]
            assert "React" in pba_cand["caption"]
            assert "Ginebra" in pba_cand["caption"] and "TNT" in pba_cand["caption"]
            assert "Arkham Horror" in ark_cand["caption"]
            assert "\n\n" in ark_cand["caption"]
            assert ark_cand["brief_json"]["evidence_url"] == arkham_url
            assert pba_cand["brief_json"]["evidence_url"] == "https://www.pba.ph/schedule"
        finally:
            fetcher.close()
            db.close()
            with engine.begin() as conn:
                if website_id is not None:
                    post_ids = list(
                        conn.scalars(
                            select(SocialPost.id).where(SocialPost.website_id == website_id)
                        )
                    )
                    if post_ids:
                        conn.execute(
                            delete(SocialPostRevision).where(
                                SocialPostRevision.social_post_id.in_(post_ids)
                            )
                        )
                        conn.execute(delete(SocialPost).where(SocialPost.id.in_(post_ids)))
                    conn.execute(
                        delete(SocialProfile).where(SocialProfile.website_id == website_id)
                    )
                    conn.execute(
                        delete(EditorialTopic).where(EditorialTopic.website_id == website_id)
                    )
                    conn.execute(
                        delete(EditorialPlan).where(EditorialPlan.website_id == website_id)
                    )
                    conn.execute(
                        delete(MediumReservation).where(
                            MediumReservation.website_id == website_id
                        )
                    )
                    conn.execute(
                        delete(WebsiteMediumAssignment).where(
                            WebsiteMediumAssignment.website_id == website_id
                        )
                    )
                if medium_ids:
                    conn.execute(delete(Medium).where(Medium.id.in_(medium_ids)))
                if website_id is not None:
                    conn.execute(delete(Website).where(Website.id == website_id))
                if source_ids:
                    conn.execute(
                        delete(SportsScheduleItem).where(
                            SportsScheduleItem.source_id.in_(source_ids)
                        )
                    )
                    conn.execute(
                        delete(ContentSourceItem).where(
                            ContentSourceItem.source_id.in_(source_ids)
                        )
                    )
                    conn.execute(delete(ContentSource).where(ContentSource.id.in_(source_ids)))
                if provider_id is not None:
                    conn.execute(delete(AiProvider).where(AiProvider.id == provider_id))
            engine.dispose()
