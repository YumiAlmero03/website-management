"""Global AI function catalog and resolution shared by the API and background workers."""

from __future__ import annotations

from dataclasses import dataclass

from app.models.ai_provider import AiProvider
from app.repositories.ai_repo import AiRepositoryProtocol
from app.schemas.ai import AiFunctionOption, AiFunctionResponse
from app.services.ai.exceptions import AiProviderNotConfiguredError

CHAT = ("openrouter", "localai")
TEXT = ("gemini", *CHAT)
IMAGE = ("gemini",)
IMAGEN_MODEL = "imagen-4.0-generate-001"


@dataclass(frozen=True)
class Function:
    group: str
    label: str
    description: str
    provider_types: tuple[str, ...] = CHAT
    automatic: str = "OpenRouter or LocalAI"


FUNCTIONS = {
    "knowledge_analysis": Function(
        "Website & content", "Website knowledge profile",
        "Summarize core pages into the website’s brand and audience profile.",
        TEXT, "Default configuration",
    ),
    "scan_keywords": Function(
        "Website & content", "Full scan keywords",
        "Suggest keywords for unapproved pages after a full website scan.",
    ),
    "keyword_refinement": Function(
        "Website & content", "Secondary keywords",
        "Refine suggestions in Content Approval and automated keyword preparation.",
    ),
    "content_source_extraction": Function(
        "Website & content", "Content source extraction",
        "Extract records, listings and schedules from retrieved sources.",
    ),
    "web_fetch_analysis": Function(
        "Website & content", "Web Fetch analysis",
        "Analyze a fetched page when extraction instructions are supplied.",
    ),
    "blog_category_classification": Function(
        "Blog planning", "Blog category discovery",
        "Classify and normalize category suggestions from website scans.",
    ),
    "planned_keyword_generation": Function(
        "Blog planning", "Planned keyword generation",
        "Generate unused phrases for the planned keyword bank.",
    ),
    "planned_keyword_preparation": Function(
        "Blog planning", "Planned keyword preparation",
        "Match queued keywords to categories and suggest article titles.",
    ),
    "blog_keyword_research": Function(
        "Blog planning", "Blog keyword research",
        "Find new keywords and topics for approved categories.",
    ),
    "blog_topic_similarity": Function(
        "Blog planning", "Topic similarity check",
        "Review possible duplicates against existing pages.",
    ),
    "blog_link_relevance": Function(
        "Blog planning", "Internal link selection",
        "Choose relevant links from approved website content.",
    ),
    "blog_research": Function(
        "Blog planning", "Research verification",
        "Check source evidence before writing a blog article.",
    ),
    "editorial_topic_suggestion": Function(
        "Editorial planner", "Editorial topic suggestions",
        "Fill gaps in the editorial plan with topic ideas.",
    ),
    "editorial_backlink_copy": Function(
        "Editorial planner", "Backlink post ideas",
        "Prepare titles and copy for approved backlink targets.",
    ),
    "editorial_random_ideas": Function(
        "Editorial planner", "Random post ideas",
        "Propose posts using available source records.",
    ),
    "website_blog_generation": Function(
        "Articles", "Website blog articles",
        "Write or regenerate Blog Planner and weekly website articles.",
        TEXT, "Gemini",
    ),
    "article_generation": Function(
        "Articles", "Medium articles",
        "Write or regenerate articles for editorial mediums.",
        TEXT, "Prefer Gemini",
    ),
    "article_correction": Function(
        "Articles", "Fix with AI",
        "Correct a website or medium article after review.",
        TEXT, "Same as article writer",
    ),
    "social_generation": Function(
        "Social media", "Social drafts",
        "Create drafts from approved content, manually or automatically.",
        TEXT, "Default or verified automation provider",
    ),
    "social_regeneration": Function(
        "Social media", "Social draft regeneration",
        "Rewrite an individual draft from its linked content.",
        TEXT, "Same as social drafts",
    ),
    "weekly_relevance": Function(
        "Social media", "Weekly backlink relevance",
        "Check which approved pages fit a social account.",
    ),
    "weekly_social_batch": Function(
        "Social media", "Weekly social captions",
        "Write captions and hashtags for approved weekly posts.",
        TEXT, "Prefer OpenRouter or LocalAI",
    ),
    "social_image_generation": Function(
        "Images", "Social post images",
        "Generate images for social drafts and weekly random posts.",
        IMAGE, "Gemini image configuration",
    ),
    "blog_image_generation": Function(
        "Images", "Blog Planner images",
        "Illustrate sections of blog articles that include inline images.",
        IMAGE, "Gemini image configuration",
    ),
    "editorial_image_generation": Function(
        "Images", "Medium article images",
        "Create featured and inline images for editorial mediums.",
        IMAGE, "Gemini image configuration",
    ),
}


def is_image_model(model: str | None) -> bool:
    return any(token in (model or "").lower() for token in ("imagen", "image", "nano-banana"))


def image_model(model: str | None) -> str:
    return model.strip() if model and is_image_model(model) else IMAGEN_MODEL


def compatible(function: Function, provider: AiProvider) -> bool:
    return bool(
        provider.is_active and provider.generation_enabled
        and provider.provider_type in function.provider_types
        and provider.selected_model.strip()
        and not provider.allow_paid_fallback
        and (function.provider_types == IMAGE or not is_image_model(provider.selected_model))
    )


def list_functions(repo: AiRepositoryProtocol) -> list[AiFunctionResponse]:
    providers = repo.list_providers()
    assignments = repo.get_function_assignments()
    return [
        AiFunctionResponse(
            key=key,
            group=spec.group,
            label=spec.label,
            description=spec.description,
            automatic=spec.automatic,
            provider_types=spec.provider_types,
            provider_id=assignments.get(key),
            options=[
                AiFunctionOption(
                    provider_id=p.id,
                    name=p.name,
                    provider_type=p.provider_type,
                    model=image_model(p.selected_model)
                    if spec.provider_types == IMAGE else p.selected_model,
                )
                for p in providers if compatible(spec, p)
            ],
        )
        for key, spec in FUNCTIONS.items()
    ]


def assigned_provider(
    repo: AiRepositoryProtocol | None, key: str, *, provider_id: int | None = None,
    inherit: str | None = None,
) -> AiProvider | None:
    """A one-off choice wins. Only an unassigned function may use automatic selection."""
    function = FUNCTIONS[key]
    if repo is None:
        return None
    if provider_id is None:
        read = getattr(repo, "get_function_assignments", None)
        assignments = read() if read else {}
        if isinstance(assignments, dict):
            provider_id = assignments.get(key)
            if provider_id is None and inherit:
                provider_id = assignments.get(inherit)
    if provider_id is None:
        return None
    provider = repo.get_provider_by_id(provider_id)
    if provider is None or not compatible(function, provider):
        raise AiProviderNotConfiguredError(
            f"The configuration for {function.label} is unavailable. "
            "Choose an active, compatible configuration in AI Management → AI Functions."
        )
    return provider
