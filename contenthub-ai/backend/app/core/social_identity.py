import hashlib
from typing import Any


def normalize_social_platform_key(key: str) -> str:
    lowered = key.strip().lower()
    return {"custom_social": "custom", "x": "twitter", "x_twitter": "twitter"}.get(lowered, lowered)


def account_key(platform: str, profile: Any, connection: Any = None) -> str:
    pub_account_id = getattr(profile, "publishing_account_id", None)
    target = (
        getattr(connection, "target_resource_id", None)
        or profile.external_account_id
        or getattr(connection, "external_account_id", None)
    )
    url = (
        (profile.profile_url or getattr(connection, "profile_url", None) or "")
        .rstrip("/")
        .casefold()
    )
    identity = (
        f"id:{target}"
        if target
        else f"pub:{pub_account_id}"
        if pub_account_id
        else f"url:{url}"
        if url
        else f"profile:{profile.id}"
    )
    return hashlib.sha256(
        f"{normalize_social_platform_key(platform)}:{identity}".encode()
    ).hexdigest()


def provider_limits(peers):
    daily = min(
        (p.daily_publishing_limit for p in peers if p.daily_publishing_limit is not None),
        default=None,
    )
    interval = max((p.min_interval_minutes or 0 for p in peers), default=0)
    return daily, interval
