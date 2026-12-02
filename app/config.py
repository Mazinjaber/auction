"""App settings. Every value can be set in `.env` or as an environment variable."""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Chosen in Phase 3 after real tests (see README "Real-data findings"):
# - memo23/copart-scraper has a real `vin` filter (full VIN or prefix) -> verified.
# - crawloop/iaai-scraper searches IAAI's keyword box, which accepts a full VIN.
# The first default (spry_frame/iaai-copart-vehicle-auction-scraper) ignores keywords
# and search URLs, so it can't look up a VIN.
COPART_ACTOR = "memo23/copart-scraper"
IAAI_ACTOR = "crawloop/iaai-scraper"
# memo23 defaults to Copart UK, so "site" must be "us".
# {vin11} = first 11 VIN characters (what Copart shows publicly); offsite = partner lots.
DEFAULT_COPART_INPUT = (
    '{"site": "us", "vin": "{vin11}", "includeOffsiteLots": true, "maxItems": 10}'
)
DEFAULT_COPART_KEYWORD_INPUT = '{"site": "us", "freeTextQuery": "{query}", "maxItems": 20}'
DEFAULT_IAAI_INPUT = '{"searchQuery": "{vin}", "maxItems": 3}'
# More Apify-based auctions (JSON list). Each was tested to find a car by its full VIN.
DEFAULT_EXTRA_SOURCES = json.dumps(
    [
        {
            "name": "copart_ca",
            "country": "CA",  # skipped when ALLOWED_STATES limits the search to US states
            "actor_id": "memo23/copart-scraper",
            "enabled": True,
            "input_template": {"site": "ca", "vin": "{vin11}", "maxItems": 10},
            "keyword_template": {"site": "ca", "freeTextQuery": "{query}", "maxItems": 20},
        },
        {
            "name": "hibid",
            "actor_id": "parseforge/hibid-scraper",
            "enabled": True,
            # With ALLOWED_STATES set to one state, HiBid searches only that state's sellers.
            "state_field": "state",
            "state_single": True,
            "input_template": {
                "mode": "lots",
                "searchText": "{vin}",
                "maxItems": 5,
                "includeDescription": True,
            },
            "keyword_template": {
                "mode": "lots",
                "searchText": "{query}",
                "maxItems": 20,
                "includeDescription": True,
            },
        },
        {
            # Manheim's PUBLIC auction lanes only (publicauction.manheim.com, no login).
            # VIN lookup only: keyword runs would cost ~$0.02 per lot returned.
            "name": "manheim",
            "actor_id": "recordsdata/manheim-scraper",
            "enabled": True,
            "input_template": {"mode": "urls", "vins": ["{vin}"], "maxItems": 3},
            "fast": True,  # measured $0 per run when the VIN isn't listed: safe for fast checks
        },
        {
            "name": "govdeals",
            "actor_id": "scrapersdelight/govdeals-auction-scraper",
            "enabled": True,
            # Usually answers in 5-35 s but sometimes takes a minute; cap it so one slow
            # source doesn't hold up every search (a timeout only affects this source).
            "timeout_s": 30,
            "input_template": {
                "searchType": "keyword",
                "keywords": ["{vin}"],
                "states": [],
                "categories": [],
                "maxLots": 5,
                "fetchDetails": True,
            },
            "keyword_template": {
                "searchType": "keyword",
                "keywords": ["{query}"],
                "states": [],
                "categories": [],
                "maxLots": 20,
                "fetchDetails": True,
            },
        },
    ]
)
DEFAULT_IAAI_KEYWORD_INPUT = '{"searchQuery": "{query}", "maxItems": 20}'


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
    # Falls back to RENDER_EXTERNAL_URL, which Render sets automatically.
    public_base_url: str = Field(
        default="http://localhost:8000",
        validation_alias=AliasChoices("PUBLIC_BASE_URL", "RENDER_EXTERNAL_URL"),
    )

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

    # --- Region ---
    # Comma-separated US state codes, e.g. "TX". Empty = everywhere. When set, sources that
    # support it only fetch those states, and any result located elsewhere is removed.
    allowed_states: str = ""

    # --- Search ---
    search_timeout_s: float = 150.0  # whole-search cap per source
    require_check_digit: bool = False
    cache_minutes: int = 15

    # --- Providers ---
    enable_mock_provider: bool = False
    apify_token: str = ""
    apify_timeout_s: float = 120.0
    enable_copart: bool = True
    copart_actor_id: str = COPART_ACTOR
    copart_input_template: str = DEFAULT_COPART_INPUT
    copart_source_field: str = ""
    copart_keyword_template: str = DEFAULT_COPART_KEYWORD_INPUT
    # Off by default: in Phase 3+ tests this actor never found a car by VIN (IAAI hides
    # search results from non-members); bid.cars covers IAAI lots with full VINs instead.
    enable_iaai: bool = False
    iaai_actor_id: str = IAAI_ACTOR
    iaai_input_template: str = DEFAULT_IAAI_INPUT
    iaai_source_field: str = ""
    iaai_keyword_template: str = DEFAULT_IAAI_KEYWORD_INPUT

    extra_apify_sources: str = DEFAULT_EXTRA_SOURCES

    # bid.cars via Scrapling: full-VIN lookup for Copart + IAAI, incl. recently sold lots
    enable_bidcars: bool = True
    bidcars_timeout_s: float = 30.0

    # --- Public Surplus index (government surplus vehicles; we crawl + index VINs) ---
    enable_publicsurplus: bool = True
    publicsurplus_states: str = "tx"  # comma-separated state codes, e.g. "tx,ok,la"
    publicsurplus_interval_minutes: int = 360
    publicsurplus_delay_s: float = 1.0  # pause between page requests (be polite)

    # --- Web-wide VIN search (search API finds pages; Scrapling opens and verifies them) ---
    web_search_provider: str = "firecrawl"  # firecrawl | brave
    web_search_api_key: str = ""  # turns the "web" source on when set
    web_search_results: int = 10  # search results to look at per VIN
    web_search_max_pages: int = 8  # pages Scrapling opens per VIN

    # --- VIN history report ---
    history_free_entries: int = 3  # free plan sees this many latest entries; Pro sees all

    # --- Landed-cost calculator (estimates; users can edit every number) ---
    transport_rate_per_mile: float = 0.90
    transport_rate_per_mile_long: float = 0.65  # beyond 1,000 miles
    transport_min: float = 200.0

    # --- Bulk VIN search (-1 = unlimited, 0 = not allowed) ---
    bulk_max_vins_free: int = 0
    bulk_max_vins_pro: int = 50
    bulk_concurrency: int = 3

    # --- Extra alert channels ---
    telegram_bot_token: str = ""
    telegram_bot_username: str = ""  # without @, for the "Connect Telegram" link
    telegram_webhook_secret: str = ""
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""  # E.164, e.g. +15551234567
    ntfy_base_url: str = "https://ntfy.sh"
    ntfy_priority: str = "urgent"  # min | low | default | high | urgent
    # Built-in notifications (Web Push). Keys are created automatically and kept in the
    # database; set these only to bring your own key pair.
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = ""  # contact for push services, e.g. mailto:you@example.com
    reminder_hours: int = 24  # remind when a watched car's sale is this close
    reminder_interval_minutes: int = 30

    # --- VIN decode ---
    nhtsa_timeout_s: float = 10.0

    # --- Watcher + alerts ---
    watch_interval_minutes: int = 60
    # Fast check: every N minutes, watched VINs are checked on the sources that cost nothing
    # when there's no new listing (bid.cars, Public Surplus, Manheim, GovDeals). 0 = off.
    fast_check_minutes: int = 10
    saved_search_interval_minutes: int = 360
    alert_webhook_url: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    alert_email_to: str = ""

    @field_validator("extra_apify_sources")
    @classmethod
    def _extra_sources(cls, v: str) -> str:
        try:
            data = json.loads(v or "[]")
        except json.JSONDecodeError as exc:
            raise ValueError(f"EXTRA_APIFY_SOURCES must be valid JSON: {exc}") from exc
        if not isinstance(data, list) or not all(
            isinstance(x, dict) and x.get("name") and x.get("actor_id") and x.get("input_template")
            for x in data
        ):
            raise ValueError("EXTRA_APIFY_SOURCES: a list of {name, actor_id, input_template}")
        return v or "[]"

    @property
    def allowed_state_set(self) -> frozenset[str]:
        return frozenset(s.strip().upper() for s in self.allowed_states.split(",") if s.strip())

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
