# CLAUDE.md — Auction VIN Finder

Guidance for Claude Code working in this repo.

## Commands
- Setup: `python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt`
- Run: `uvicorn app.main:app --reload` (set `ENABLE_MOCK_PROVIDER=true` for the demo VIN `1HGCM82633A004352`)
- Docker (API + Postgres): `docker compose up --build`
- Real Apify runs: the token is injected by the cloud proxy; run the app with `APIFY_TOKEN=proxy-injected`
- Deploy (free): Render (`render.yaml`) + Neon Postgres; keep-awake pings go to `/ping` (no DB)
- Tests: `pytest -q` · Lint: `ruff check .` · Format: `ruff format .`
- New migration: `alembic revision --autogenerate -m "..."`, review the file, then `alembic check`

## Rules
1. Commit after every phase; run `pytest -q` and `ruff check .` before each commit.
2. Never call real external APIs in tests: mock with respx (see `tests/conftest.py::http_mock`).
3. Every auction source is a `Provider` (`app/providers/base.py`); routes never call a source directly.
4. One failing or slow source must never break a search (the aggregator returns per-source status).
5. Secrets only in `.env`. Every setting must be in `.env.example` (enforced by `tests/test_env_example.py`).
6. Schema changes go through Alembic, never `create_all`. Keep `alembic check` clean.
7. Never put tokens in URLs or error messages (the Apify token is sent as a Bearer header; httpx logs are at WARNING).
8. Every query on user data filters by `user_id`. Customer alerts never use the global channels.
9. Plan limits: -1 = unlimited, 0 = not allowed. Only non-cached searches count.
10. Background jobs that run on a schedule go through `app/joblock.single_instance`.

## Layout
- `app/main.py` app factory `create_app(settings)`, lifespan, middleware, routes
- `app/vin.py` VIN clean/validate/match · `app/normalize.py` raw → `Lot` (`FIELD_KEYS`)
- `app/aggregator.py` parallel `search_all` / `search_keywords_all` · `app/decoder.py` NHTSA decode
- `app/db.py` models + `record_sightings` / `history_for` · `app/cache.py` search cache
- `app/alerts.py` webhook/email · `app/watcher.py` watch job · `app/saved_searches.py`
- `app/auth.py` signup/login/JWT, `current_user` (API_KEY header = admin) · `app/plans.py` limits
- `app/billing.py` Stripe REST via httpx + webhook signature check
- `app/ratelimit.py` in-memory limiter · `app/logging_setup.py` text/JSON logs · `app/joblock.py`
- `app/registry.py` providers from settings · `app/static/index.html` the whole UI (vanilla JS)

## Status
- [x] Phase 1: core search engine
- [x] Phase 2: API, DB (Alembic), cache, watchlist, alerts, UI
- [~] Phase 3: real data. Done: original actor proven unusable (ignores input); switched to
      memo23/copart-scraper (VIN filter verified) + crawloop/iaai-scraper; real fixtures + tests;
      cost ~$0.012 per VIN search. Open: verify IAAI with a full VIN of a listed car.
- [x] Phase 4: accounts (argon2 + JWT), plans (402/429), Stripe test mode, saved searches, UI
- [x] Phase 5: Dockerfile (non-root), compose (api + postgres), JSON logs, /health DB check,
      Sentry, rate limits, Postgres job lock, GitHub Actions CI, DigitalOcean deploy guide

## Next tasks
1. Phase 3: search one full VIN that's listed on IAAI now; if IAAI doesn't find it, try
   another IAAI actor (see README "Switching or re-checking an actor").
2. Password reset + email verification (needs SMTP).
3. Move rate limits to Redis if running more than 1 instance.
4. Replace scraper providers with a licensed data feed before charging customers (see README legal note).
