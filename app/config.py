"""App settings. Every value can be set in `.env` or as an environment variable."""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_ACTOR = "spry_frame/iaai-copart-vehicle-auction-scraper"
# Every search field is set explicitly: Apify fills missing fields with the actor's defaults,
# and this actor's `searchUrls` default is an IAAI Toyota search (paid, irrelevant results).
DEFAULT_COPART_INPUT = (
    '{"copartKeywords": ["{vin}"], "keywords": [], "searchUrls": [], '
    '"copartSearchUrls": [], "maxItems": 5}'
)
DEFAULT_IAAI_INPUT = (
    '{"keywords": ["{vin}"], "copartKeywords": [], "searchUrls": [], '
    '"copartSearchUrls": [], "maxItems": 5}'
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- App ---
    app_name: str = "Auction VIN Finder"
    log_level: str = "INFO"
    database_url: str = "sqlite:///./data/app.db"
    auto_migrate: bool = True  # run `alembic upgrade head` on startup
    enable_scheduler: bool = True

    # --- Security ---
    api_key: str = ""  # when set, /api/* needs header X-API-Key (admin override in Phase 4)

    # --- Search ---
    search_timeout_s: float = 150.0  # whole-search cap per source
    require_check_digit: bool = False
    cache_minutes: int = 15

    # --- Providers ---
    enable_mock_provider: bool = False
    apify_token: str = ""
    apify_timeout_s: float = 120.0
    enable_copart: bool = True
    copart_actor_id: str = DEFAULT_ACTOR
    copart_input_template: str = DEFAULT_COPART_INPUT
    copart_source_field: str = "source"
    enable_iaai: bool = True
    iaai_actor_id: str = DEFAULT_ACTOR
    iaai_input_template: str = DEFAULT_IAAI_INPUT
    iaai_source_field: str = "source"

    # --- VIN decode ---
    nhtsa_timeout_s: float = 10.0

    # --- Watcher + alerts ---
    watch_interval_minutes: int = 60
    alert_webhook_url: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    alert_email_to: str = ""

    @field_validator("copart_input_template", "iaai_input_template")
    @classmethod
    def _must_be_json(cls, v: str) -> str:
        try:
            json.loads(v)
        except json.JSONDecodeError as exc:  # fail fast at startup, not mid-search
            raise ValueError(f"input template must be valid JSON: {exc}") from exc
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
