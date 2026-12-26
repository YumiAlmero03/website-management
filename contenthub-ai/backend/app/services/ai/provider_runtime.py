"""Turn a saved configuration into arguments for the matching provider client."""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.core.security import decrypt_secret
from app.models.ai_provider import AiProvider
from app.repositories.ai_repo import SQLAlchemyAiRepository
from app.services.ai.exceptions import AiProviderNotConfiguredError
from app.services.ai.function_routing import CHAT
from app.services.ai.localai import LocalAiProvider, normalize_localai_base_url
from app.services.ai.provider import AiProviderClientProtocol, ProviderGenerationResult

PROVIDER_NAMES = {"openrouter": "OpenRouter", "localai": "LocalAI", "gemini": "Gemini"}


def provider_key(settings: Settings, provider: AiProvider) -> str:
    if provider.encrypted_api_key:
        return decrypt_secret(provider.encrypted_api_key, settings.app_encryption_key)
    kind = provider.provider_type
    if kind == "localai":
        # Local endpoints may be anonymous. Only send an environment key to its own server.
        if not provider.base_url or normalize_localai_base_url(provider.base_url) == (
            normalize_localai_base_url(settings.localai_base_url)
        ):
            return (getattr(settings, "localai_api_key", "") or "").strip()
        return ""
    if kind == "openrouter":
        key = (getattr(settings, "openrouter_api_key", "") or "").strip()
        if provider.base_url and normalize_localai_base_url(provider.base_url) != (
            normalize_localai_base_url(settings.openrouter_base_url)
        ):
            key = ""
    elif kind == "gemini":
        key = settings.gemini_api_key.strip()
    else:
        raise AiProviderNotConfiguredError("Unsupported AI configuration.")
    if not key:
        raise AiProviderNotConfiguredError(
            f"Add an API key for {provider.name} in AI Management."
        )
    return key


def chat_base_url(settings: Settings, provider: AiProvider) -> str:
    if provider.provider_type not in CHAT:
        raise AiProviderNotConfiguredError("Select an OpenRouter or LocalAI configuration.")
    return (provider.base_url or (
        settings.openrouter_base_url if provider.provider_type == "openrouter"
        else settings.localai_base_url
    )).strip()


def chat_config(settings: Settings, provider: AiProvider) -> dict[str, Any]:
    return {
        "provider_id": provider.id,
        "base_url": chat_base_url(settings, provider),
        "api_key": provider_key(settings, provider),
        "model_name": provider.selected_model,
        "timeout_seconds": provider.request_timeout_seconds,
        "max_output_tokens": provider.max_output_tokens,
    }


def research_config(
    repo: SQLAlchemyAiRepository, settings: Settings, provider: AiProvider | None = None,
) -> tuple[int | None, str | None, tuple[str, str, str, int] | None]:
    """Category and keyword research share the same automatic database and env policy."""
    provider = provider or repo.default_research_provider()
    if provider:
        return provider.id, provider.provider_type, (
            chat_base_url(settings, provider), provider_key(settings, provider),
            provider.selected_model, provider.request_timeout_seconds,
        )
    if (
        getattr(settings, "openrouter_enabled", False)
        and settings.openrouter_api_key.strip() and settings.openrouter_model.strip()
    ):
        return None, "openrouter", (
            settings.openrouter_base_url, settings.openrouter_api_key.strip(),
            settings.openrouter_model.strip(), settings.openrouter_timeout_seconds,
        )
    if settings.localai_enabled and settings.localai_base_url and settings.localai_model:
        return None, "localai", (
            settings.localai_base_url, settings.localai_api_key or "",
            settings.localai_model, settings.localai_timeout_seconds,
        )
    return None, None, None


def generate_structured(
    settings: Settings, provider: AiProvider, gemini: AiProviderClientProtocol, *,
    api_key: str, system_instruction: str, user_prompt: str, response_schema: dict[str, Any],
    temperature: float, max_output_tokens: int, allow_retries: bool = True,
) -> ProviderGenerationResult:
    params = {
        "api_key": api_key,
        "model_name": provider.selected_model,
        "system_instruction": system_instruction,
        "user_prompt": user_prompt,
        "temperature": temperature,
        "max_output_tokens": max_output_tokens,
        "timeout_seconds": provider.request_timeout_seconds,
    }
    if provider.provider_type in CHAT:
        return LocalAiProvider().evaluate_blog_context(
            base_url=chat_base_url(settings, provider),
            json_schema=response_schema,
            **params,
        )
    if provider.provider_type != "gemini":
        raise AiProviderNotConfiguredError("Unsupported AI configuration.")
    return gemini.generate_structured(
        response_schema=response_schema, **params,
        **({} if allow_retries else {"allow_retries": False}),
    )
