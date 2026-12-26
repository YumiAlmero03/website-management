from __future__ import annotations

import httpx

from app.config import Settings
from app.core.exceptions import ValidationAppError
from app.services.social.base import (
    FUTURE_PROVIDER_CATALOG,
    SocialIntegrationAdapter,
    SocialProviderMetadata,
)
from app.services.social.facebook_integration import FacebookSocialIntegrationAdapter


class SocialIntegrationRegistry:
    """Registry for centralized social integration adapters (Facebook active, others planned)."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.transport = transport
        self._adapters: dict[str, SocialIntegrationAdapter] = {
            "facebook": FacebookSocialIntegrationAdapter(
                settings=self.settings, transport=self.transport
            ),
        }

    def catalog(self) -> list[SocialProviderMetadata]:
        active = [adapter.metadata for adapter in self._adapters.values()]
        return [*active, *FUTURE_PROVIDER_CATALOG]

    def get(self, platform_key: str) -> SocialIntegrationAdapter:
        key = platform_key.strip().lower()
        adapter = self._adapters.get(key)
        if adapter is None:
            raise ValidationAppError(
                f"Centralized integration for '{platform_key}' is not yet implemented."
            )
        return adapter
