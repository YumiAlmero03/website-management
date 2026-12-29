"""Task ordering and dependency policy shared by scheduled and on-demand runs."""

from collections.abc import Iterable

from app.models.automation import AutomationRule

PUBLISH_KINDS = {"social_publish", "article_publish", "website_blog_publish"}
SOURCE_KINDS = {"content_source_refresh", "sports_schedule_sync"}
MEDIUM_KINDS = {
    "backlink_prepare",
    "random_prepare",
    "medium_targets",
    "manual_task_creation",
    "medium_editorial_plan",
}
GLOBAL_KINDS = {"daily_report", "resource_guardian", "maintenance"}

ORDER_GROUPS = (
    ("scan",),
    ("keywords", "approval_prep"),
    ("content_source_refresh", "sports_schedule_sync"),
    ("planned_keywords_generate", "search_console", "keyword_opportunities", "content_gaps"),
    ("website_blog_prepare",),
    (
        "weekly_plan",
        "monthly_plan",
        "medium_targets",
        "medium_editorial_plan",
        "backlink_prepare",
        "random_prepare",
        "manual_task_creation",
        "article_generate",
        "article_seo",
    ),
    ("social_drafts",),
    ("index_recheck", "google_submit"),
    (
        "backlink_detect",
        "backlink_verify",
        "backlink_live_check",
        "backlink_indexnow",
        "backlink_google_inspect",
        "backlink_index_recheck",
        "backlink",
    ),
    ("daily_report",),
    ("resource_guardian", "maintenance"),
)
DEFAULT_ORDER = {kind: i for i, group in enumerate(ORDER_GROUPS, 1) for kind in group}
DEFAULT_ORDER.update(dict.fromkeys(PUBLISH_KINDS, 1))
# Only link actual work. A prerequisite's schedule is never pulled forward.
DEPENDENCIES = {
    "keywords": ("scan",),
    "approval_prep": ("keywords",),
    "planned_keywords_generate": ("keywords",),
    "website_blog_prepare": ("planned_keywords_generate",),
    "weekly_plan": ("keywords",),
    "monthly_plan": ("keywords",),
    "social_drafts": ("approval_prep",),
    "article_generate": ("weekly_plan", "monthly_plan"),
    "article_seo": ("article_generate",),
    "index_recheck": ("scan",),
    "google_submit": ("index_recheck",),
    "backlink_verify": ("backlink_detect",),
    "backlink_indexnow": ("backlink_verify",),
    "backlink_google_inspect": ("backlink_verify",),
    "backlink_index_recheck": ("backlink_verify",),
}


def prerequisites(kind: str) -> set[str]:
    required = set(DEPENDENCIES.get(kind, ()))
    for parent in tuple(required):
        required.update(prerequisites(parent))
    return required


def task_order(rules: Iterable[AutomationRule]) -> list[AutomationRule]:
    remaining = {row.kind: row for row in rules}
    ordered = []
    while remaining:
        ready = (
            row for row in remaining.values() if not prerequisites(row.kind) & remaining.keys()
        )
        rule = min(
            ready,
            key=lambda r: (
                r.kind not in PUBLISH_KINDS,
                r.priority,
                DEFAULT_ORDER.get(r.kind, 50),
                r.kind,
            ),
        )
        ordered.append(remaining.pop(rule.kind))
    return ordered
