"""Build the list of enabled providers from settings."""

from __future__ import annotations

from app.config import Settings
from app.providers.apify import ApifyProvider
from app.providers.base import Provider
from app.providers.mock import MockProvider


def build_providers(settings: Settings) -> list[Provider]:
    providers: list[Provider] = []
    if settings.apify_token:
        if settings.enable_copart:
            providers.append(
                ApifyProvider(
                    name="copart",
                    actor_id=settings.copart_actor_id,
                    input_template=settings.copart_input_template,
                    token=settings.apify_token,
                    timeout_s=settings.apify_timeout_s,
                    source_field=settings.copart_source_field or None,
                    keyword_template=settings.copart_keyword_template,
                )
            )
        if settings.enable_iaai:
            providers.append(
                ApifyProvider(
                    name="iaai",
                    actor_id=settings.iaai_actor_id,
                    input_template=settings.iaai_input_template,
                    token=settings.apify_token,
                    timeout_s=settings.apify_timeout_s,
                    source_field=settings.iaai_source_field or None,
                    keyword_template=settings.iaai_keyword_template,
                )
            )
    if settings.enable_mock_provider:
        providers.append(MockProvider())
    return providers
