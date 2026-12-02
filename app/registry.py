"""Build the list of enabled providers from settings."""

from __future__ import annotations

import json

from app.config import Settings
from app.indexer import IndexProvider
from app.providers.apify import ApifyProvider
from app.providers.base import Provider
from app.providers.bidcars import BidCarsProvider
from app.providers.mock import MockProvider
from app.providers.websweep import WebSweepProvider


def _with_states(template: str | dict, field: str, states: list[str], single: bool) -> dict:
    """Add a state filter to an actor input template (only when the region is limited)."""
    tpl = json.loads(template) if isinstance(template, str) else dict(template)
    if states and not (single and len(states) > 1):
        tpl[field] = states[0] if single else states
    return tpl


def build_providers(settings: Settings) -> list[Provider]:
    providers: list[Provider] = []
    states = sorted(settings.allowed_state_set)
    if settings.apify_token:
        if settings.enable_copart:
            providers.append(
                ApifyProvider(
                    name="copart",
                    actor_id=settings.copart_actor_id,
                    # Copart filters yards by state server-side (verified with "TX").
                    input_template=_with_states(
                        settings.copart_input_template, "locationStates", states, single=False
                    ),
                    token=settings.apify_token,
                    timeout_s=settings.apify_timeout_s,
                    source_field=settings.copart_source_field or None,
                    keyword_template=_with_states(
                        settings.copart_keyword_template, "locationStates", states, single=False
                    ),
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
        names = {p.name for p in providers}
        for spec in json.loads(settings.extra_apify_sources or "[]"):
            if not spec.get("enabled", True) or spec["name"] in names:
                continue
            if states and spec.get("country", "US") != "US":
                continue  # e.g. Copart Canada when the search is limited to US states
            template = spec["input_template"]
            keyword_template = spec.get("keyword_template")
            if spec.get("state_field"):
                single = bool(spec.get("state_single"))
                template = _with_states(template, spec["state_field"], states, single=single)
                if keyword_template:
                    keyword_template = _with_states(
                        keyword_template, spec["state_field"], states, single=single
                    )
            names.add(spec["name"])
            providers.append(
                ApifyProvider(
                    name=spec["name"],
                    actor_id=spec["actor_id"],
                    input_template=template,
                    token=settings.apify_token,
                    timeout_s=float(spec.get("timeout_s") or settings.apify_timeout_s),
                    source_field=spec.get("source_field"),
                    keyword_template=keyword_template,
                )
            )
            providers[-1].fast_ok = bool(spec.get("fast"))
    if settings.enable_bidcars:
        providers.append(BidCarsProvider(timeout_s=settings.bidcars_timeout_s))
    if settings.enable_publicsurplus:
        providers.append(IndexProvider("publicsurplus"))  # free: searches our own index
    if settings.web_search_api_key:
        providers.append(
            WebSweepProvider(
                backend=settings.web_search_provider,
                api_key=settings.web_search_api_key,
                results=settings.web_search_results,
                max_pages=settings.web_search_max_pages,
            )
        )
    if settings.enable_mock_provider:
        providers.append(MockProvider())
    return providers
