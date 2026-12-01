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
DEFAULT_COPART_KEYWORD_INPUT = (
    '{"copartKeywords": ["{query}"], "keywords": [], "searchUrls": [], '
    '"copartSearchUrls": [], "maxItems": 20}'
)
DEFAULT_IAAI_KEYWORD_INPUT = (
    '{"keywords": ["{query}"], "copartKeywords": [], "searchUrls": [], '
    '"copartSearchUrls": [], "maxItems": 20}'
)
DEFAULT_IAAI_INPUT = (
    '{"keywords": ["{vin}"], "copartKeywords": [], "searchUrls": [], '
    '"copartSearchUrls": [], "maxItems": 5}'
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- App ---
    app_name: str = "Auction VIN Finder"
    environment: str = "development"
    log_level: str = "INFO"
    log_format: str = "text"  # text | json
    sentry_dsn: str = ""
    sentry_traces_sample_rate: float = 0.0
    database_url: str = "sqlite:///./data/app.db"
    auto_migrate: bool = True  # run `alembic upgrade head` on startup
    enable_scheduler: bool = True

    # --- Security / accounts ---
    api_key: str = ""  # admin override: header X-API-Key acts as the admin user
    jwt_secret: str = ""  # REQUIRED in production; blank = random per process (dev only)
    access_token_minutes: int = 60 * 24 * 7
    allow_signup: bool = True
    public_base_url: str = "http://localhost:8000"

    # --- Plans (-1 = unlimited, 0 = not allowed) ---
    free_max_watched: int = 3
    free_searches_per_day: int = 10
    free_max_saved_searches: int = 0  # saved searches run scrapers on a schedule: Pro only
    pro_max_watched: int = -1
    pro_searches_per_day: int = -1
    pro_max_saved_searches: int = -1

    # --- Stripe (test mode) ---
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_id_pro: str = ""
    stripe_allow_live: bool = False  # safety: refuse sk_live_ keys unless true

    # --- Rate limits (per minute; 0 = off) ---
    rate_limit_search_per_minute_user: int = 10
    rate_limit_search_per_minute_ip: int = 30
    rate_limit_auth_per_minute_ip: int = 10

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
    copart_keyword_template: str = DEFAULT_COPART_KEYWORD_INPUT
    enable_iaai: bool = True
    iaai_actor_id: str = DEFAULT_ACTOR
    iaai_input_template: str = DEFAULT_IAAI_INPUT
    iaai_source_field: str = "source"
    iaai_keyword_template: str = DEFAULT_IAAI_KEYWORD_INPUT

    # --- VIN decode ---
    nhtsa_timeout_s: float = 10.0

    # --- Watcher + alerts ---
    watch_interval_minutes: int = 60
    saved_search_interval_minutes: int = 360
    alert_webhook_url: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    alert_email_to: str = ""

    @field_validator("jwt_secret")
    @classmethod
    def _strong_secret(cls, v: str) -> str:
        if v and len(v) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters (or blank in dev)")
        return v

    @field_validator(
        "copart_input_template",
        "iaai_input_template",
        "copart_keyword_template",
        "iaai_keyword_template",
    )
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
