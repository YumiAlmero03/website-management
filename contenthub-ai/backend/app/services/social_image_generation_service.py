from __future__ import annotations

import time
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from app.config import Settings
from app.core.security import decrypt_secret
from app.models.media_asset import MediaAsset
from app.repositories.ai_repo import AiRepositoryProtocol
from app.repositories.media_repo import MediaRepositoryProtocol
from app.services.ai.exceptions import AiProviderNotConfiguredError, AiResponseValidationError
from app.services.ai.prompt_log import classify_ai_log_status, start_ai_prompt_log
from app.services.content.media import (
    ALLOWED_IMAGE_MIMES,
    MediaValidationError,
    validate_image_bytes,
)

IMAGEN_MODEL = "imagen-4.0-generate-001"


class ImageGenerationProvider(Protocol):
    def generate_image(
        self,
        *,
        api_key: str,
        model_name: str,
        prompt: str,
        timeout_seconds: int = 45,
    ) -> bytes: ...


def _is_image_model_name(model_name: str | None) -> bool:
    low = (model_name or "").strip().lower()
    return any(token in low for token in ("imagen", "image", "nano-banana"))


class SocialImageGenerationService:
    def __init__(
        self,
        *,
        settings: Settings,
        ai_repo: AiRepositoryProtocol,
        media_repo: MediaRepositoryProtocol,
        provider_client: ImageGenerationProvider,
    ) -> None:
        self.settings = settings
        self.ai_repo = ai_repo
        self.media_repo = media_repo
        self.provider_client = provider_client

    def _provider_and_api_key(self) -> tuple[Any, str, str]:
        provider = None
        list_fn = getattr(self.ai_repo, "list_providers", None)
        if callable(list_fn):
            candidates = [
                p
                for p in list_fn()
                if getattr(p, "provider_type", None) == "gemini"
                and getattr(p, "is_active", True)
                and getattr(p, "generation_enabled", True)
            ]
            # Prefer a dedicated image-generation Gemini provider (by model or name)
            provider = next(
                (
                    p
                    for p in candidates
                    if _is_image_model_name(getattr(p, "selected_model", None))
                    or "image" in (getattr(p, "name", None) or "").lower()
                ),
                None,
            )
        if provider is None:
            provider = self.ai_repo.get_default_provider()
        if provider is None or provider.provider_type != "gemini":
            raise AiProviderNotConfiguredError(
                "Set an active Gemini provider as the default to generate images."
            )
        if not provider.generation_enabled:
            raise AiProviderNotConfiguredError(
                "Image generation is disabled for the default Gemini provider."
            )
        selected = (getattr(provider, "selected_model", None) or "").strip()
        model_name = selected if _is_image_model_name(selected) else IMAGEN_MODEL
        if provider.encrypted_api_key:
            return (
                provider,
                decrypt_secret(provider.encrypted_api_key, self.settings.app_encryption_key),
                model_name,
            )
        if self.settings.gemini_api_key.strip():
            return provider, self.settings.gemini_api_key.strip(), model_name
        raise AiProviderNotConfiguredError(
            "The default Gemini provider does not have an API key configured."
        )

    def _api_key(self) -> str:
        _, key, _ = self._provider_and_api_key()
        return key

    def generate_for_website(
        self,
        *,
        website_id: int,
        prompt: str,
        image_context: str = "social media image",
        alt_text: str | None = None,
        task_type: str = "social_image_generation",
    ) -> MediaAsset:
        cleaned_prompt = prompt.strip()
        if len(cleaned_prompt) < 5 or len(cleaned_prompt) > 1500:
            raise AiResponseValidationError("Image prompt must be between 5 and 1500 characters.")

        provider, api_key, model_name = self._provider_and_api_key()
        full_prompt = (
            f"Create a polished, editorial-quality {image_context} that visually "
            "represents the supplied context. Do not include text, logos, or watermarks.\n\n"
            f"Post context: {cleaned_prompt}"
        )
        is_editorial = task_type == "editorial_image_generation"
        started = time.monotonic()
        log_session = start_ai_prompt_log(
            ai_repo=self.ai_repo,
            encryption_key=self.settings.app_encryption_key,
            task_type=task_type,
            model_name=model_name,
            ai_provider_id=getattr(provider, "id", None),
            website_id=website_id,
            user_prompt=full_prompt,
            api_key=api_key,
            initial_message=(
                f"Started editorial blog image generation using {model_name}."
                if is_editorial
                else f"Started social image generation using {model_name}."
            ),
        )
        try:
            log_session.step(
                "request_sent",
                f"Sending image generation prompt to {model_name} "
                f"(timeout {self.settings.ai_request_timeout_seconds}s).",
            )
            image_bytes = self.provider_client.generate_image(
                api_key=api_key,
                model_name=model_name,
                prompt=full_prompt,
                timeout_seconds=self.settings.ai_request_timeout_seconds,
            )
        except Exception as exc:
            log_session.finish(
                status=classify_ai_log_status(exc),
                latency_ms=int((time.monotonic() - started) * 1000),
                exception=exc,
            )
            raise
        latency_ms = int((time.monotonic() - started) * 1000)
        log_session.step(
            "response_received",
            f"Received {len(image_bytes):,} image bytes. Validating format...",
        )
        try:
            mime_type, width, height, checksum = validate_image_bytes(
                image_bytes,
                max_file_bytes=self.settings.media_max_file_bytes,
                max_dimension_px=self.settings.media_max_dimension_px,
            )
        except MediaValidationError as exc:
            log_session.finish(
                status="invalid_response",
                response_text=f"Invalid image payload ({len(image_bytes)} bytes)",
                latency_ms=latency_ms,
                error_code="MEDIA_VALIDATION_ERROR",
                error_message=str(exc),
            )
            raise AiResponseValidationError(str(exc)) from exc
        extension = ALLOWED_IMAGE_MIMES[mime_type]
        filename_prefix = "editorial" if is_editorial else "social"
        filename = f"{filename_prefix}_{website_id}_{uuid4().hex}.{extension}"
        relative_path = Path("images") / filename
        destination = self.settings.resolved_storage_root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)

        try:
            destination.write_bytes(image_bytes)
            asset = self.media_repo.create(
                website_id=website_id,
                file_name=filename,
                file_path=relative_path.as_posix(),
                source_url=None,
                mime_type=mime_type,
                file_size=len(image_bytes),
                width=width,
                height=height,
                alt_text=(alt_text or f"AI-generated {image_context}: {cleaned_prompt}")[:255],
                checksum=checksum,
            )
            log_session.finish(
                status="succeeded",
                response_text=(
                    f"Generated {mime_type} image ({width}x{height}, "
                    f"{len(image_bytes)} bytes) saved as {filename}"
                ),
                latency_ms=latency_ms,
            )
            return asset
        except Exception:
            with suppress(OSError):
                destination.unlink(missing_ok=True)
            raise
