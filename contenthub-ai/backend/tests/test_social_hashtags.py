from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.models.platform import Platform
from app.models.social_profile import SocialProfile
from app.services import social_trends
from app.services.ai.banned_word_matching import BannedWordMatcher
from app.services.ai.localai import LocalAiRandomTopicItem
from app.services.ai.response_validator import (
    GeneratedProfileDraftItem,
    assemble_and_validate_draft,
)
from app.services.editorial.random_post_copy import natural_item_fallback
from app.services.editorial.weekly_social import SocialWriter, valid_captions
from app.services.scanner.security import SafeHttpFetcher
from tests.conftest import public_dns_resolver


def destination():
    return (
        SocialProfile(
            id=5,
            platform_id=2,
            profile_name="Page (editor.name+work@example.test)",
            include_source_url=True,
            include_hashtags=True,
            default_hashtags=["#Default"],
        ),
        Platform(
            platform_key="twitter",
            supports_hashtags=True,
            supports_title=True,
            supports_cta=True,
            supports_source_url=True,
            url_counts_as_chars=23,
            default_max_chars=280,
        ),
    )


def draft(*, caption="Game night in Manila!", tags=(), **overrides):
    profile, platform = destination()
    options = dict(
        item=GeneratedProfileDraftItem(
            social_profile_id=5,
            platform="twitter",
            caption=caption,
            hashtags=list(tags),
        ),
        profile=profile,
        platform=platform,
        source_url=None,
        website_default_hashtags=["#Site"],
        website_restricted_keywords=["quick win"],
    )
    return assemble_and_validate_draft(**{**options, **overrides})


def test_email_tags_removed_from_every_generated_field_before_fallback():
    profile, _ = destination()
    profile.default_hashtags = ["#person@example.com", "#EditorName"]
    result = draft(
        profile=profile,
        item=GeneratedProfileDraftItem(
            social_profile_id=5,
            platform="twitter",
            title="Updates #EditorNameWorkExampleTest",
            caption="Game night #a+b@news.test #EditorName!\n\nContact info@club.test.",
            cta="Join now #editor_name_work_example_test",
            hashtags=[
                "#a+b@news.test",
                "#person%40example.com",
                "#a＠x.net",
                "#EditorNameWork",
                "https://example.test",
                "#SomeOneGmailCom",
            ],
        ),
        website_default_hashtags=["#admin@club.test", "#Café"],
    )
    assert result.title == "Updates"
    assert result.caption == "Game night!\n\nContact info@club.test."
    assert result.cta_text == "Join now"
    assert result.hashtags == ["#Café"]
    assert result.assembled_content == result.caption + "\n\nJoin now\n\n#Café"


def test_only_whole_related_trends_are_added_once_and_must_fit():
    result = draft(
        caption="Game night in Manila! #PBA",
        tags=["#Manila", "#PBA", "#Live", "#LIVE", "#QuickWin"],
        trends=("Rain", "Nila", "Quick Win", "Play Off", "Manila", "GameNight", "Finals"),
        topic_terms=("Quick win play off finals",),
        banned_phrases=("play off",),
    )
    assert result.hashtags == ["#Manila", "#GameNight", "#Live"]
    assert result.assembled_content.count("#PBA") == 1
    assert result.character_count == len(result.assembled_content)
    profile, _ = destination()
    url = "https://example.com/articles/game-night-in-the-city"
    profile.character_limit = len("Game night in Manila!") + 2 + 23
    tight = draft(profile=profile, trends=("Manila",), source_url=url)
    assert tight.assembled_content == f"{tight.caption}\n\n{url}"
    assert tight.character_count == profile.character_limit
    assert tight.hashtags == []


@pytest.mark.parametrize("enabled,supported", [(False, True), (True, False)])
def test_tags_disabled_for_destination(enabled, supported):
    profile, platform = destination()
    profile.include_hashtags = enabled
    platform.supports_hashtags = supported
    result = draft(
        profile=profile,
        platform=platform,
        caption="In Manila #owner@example.test",
        trends=("Manila",),
        tags=("City",),
    )
    assert result.assembled_content == "In Manila"
    assert result.hashtags == []


def test_local_copies_never_make_a_tag_out_of_an_address():
    item = LocalAiRandomTopicItem(
        caption="Watch tonight! #test@club.org", hashtags=["test@club.org", "#TestClubOrg", "PBA"]
    )
    assert item.hashtags == ["#PBA"]
    assert item.caption == "Watch tonight!"
    fallback = natural_item_fallback(
        SimpleNamespace(title="a", extracted_text="An update from the league"),
        SimpleNamespace(name="editor@example.test"),
        SimpleNamespace(category="social"),
    )
    assert fallback["hashtags"] == []


def test_weekly_random_draft_uses_its_own_topic_and_tags():
    writer = object.__new__(SocialWriter)
    writer.profile, writer.platform = destination()
    writer.site = SimpleNamespace(
        id=1,
        default_hashtags=[],
        restricted_keywords=[],
        primary_language="en",
    )
    writer.ed = SimpleNamespace()
    writer.medium = SimpleNamespace(account_name="other@page.test")
    writer.gemini = SimpleNamespace(id=1)
    writer.account = "page"
    writer.bans = BannedWordMatcher([])
    writer.repo = Mock()
    writer.repo.duplicate.return_value = False
    writer.limit = 280
    writer.trends = ("Manila", "City League")
    slot = SimpleNamespace(
        post_type="random_post",
        scheduled_at=datetime(2030, 1, 1),
        idempotency_key="weekly_social:test",
    )
    captions = valid_captions(
        '{"posts":[{"planned_post_id":7,"caption":"Watch tonight! #editor.name+work@example.test",'
        '"hashtags":["#EditorNameWorkExampleTest","#OtherAtPageDotTest","#Playoffs"]}]}',
        {7},
    )
    writer.draft(slot, ({"title": "City League schedule"}, 33, None), *captions[7], "mock")
    post = writer.repo.save.call_args.args[1]
    assert post.hashtags_json == ["#CityLeague", "#Playoffs"]
    assert post.assembled_content == "Watch tonight!\n\n#CityLeague #Playoffs"
    assert post.status == "pending_review"


def test_worker_reads_only_public_lists_and_caches_by_region(test_settings, monkeypatch):
    requests = []

    def respond(request):
        requests.append(str(request.url))
        if request.url.host == "mastodon.social":
            return httpx.Response(200, json=[{"name": "GameNight"}, {}, None])
        if request.url.params["geo"] == "PH":
            return httpx.Response(
                200,
                content=b"<rss><channel><item><title>Manila</title></item></channel></rss>",
            )
        return httpx.Response(302, headers={"Location": "https://other.example/"})

    monkeypatch.setattr(
        social_trends,
        "SafeHttpFetcher",
        lambda **kwargs: SafeHttpFetcher(
            **kwargs,
            resolver=public_dns_resolver,
            transport=httpx.MockTransport(respond),
        ),
    )
    for region in ("Philippines", "ph"):
        assert social_trends.current_trends(test_settings, region) == ("GameNight", "Manila")
    for region in ("US", "owner@example.org"):
        assert social_trends.current_trends(test_settings, region) == ("GameNight",)
    assert requests == [
        "https://mastodon.social/api/v1/trends/tags?limit=20",
        "https://trends.google.com/trending/rss?geo=PH",
        "https://trends.google.com/trending/rss?geo=US",
    ]


def test_offline_trends_still_allow_valid_defaults(test_settings):
    trends = social_trends.current_trends(test_settings, "PH")
    assert trends == ()
    assert draft(tags=["#bad@example.org"], trends=trends).hashtags == ["#Default"]
