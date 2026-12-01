# CLAUDE.md — Auction VIN Finder

Guidance for Claude Code working in this repo.

## Commands
- Setup: `python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt`
- Run: `uvicorn app.main:app --reload` (set `ENABLE_MOCK_PROVIDER=true` for the demo VIN `1HGCM82633A004352`)
- Tests: `pytest -q` · Lint: `ruff check .` · Format: `ruff format .`
- New migration: `alembic revision --autogenerate -m "..."` then review the file in `alembic/versions/`

## Rules
1. Commit after every phase; run `pytest -q` and `ruff check .` before each commit.
2. Never call real external APIs in tests — mock with respx (see `tests/conftest.py::http_mock`).
3. Every auction source is a `Provider` (`app/providers/base.py`); routes never call a source directly.
4. One failing/slow source must never break a search (aggregator returns per-source status).
5. Secrets only in `.env`. Every setting must be in `.env.example` (enforced by `tests/test_env_example.py`).
6. Schema changes go through Alembic, never `create_all`.
7. Never put tokens in URLs or error messages (Apify token is sent as a Bearer header).

## Layout
- `app/main.py` app factory `create_app(settings)`, lifespan, routes
- `app/vin.py` VIN clean/validate/match · `app/normalize.py` raw → `Lot` (`FIELD_KEYS`)
- `app/aggregator.py` parallel search · `app/decoder.py` NHTSA decode
- `app/db.py` models + `record_sightings` · `app/cache.py` search cache
- `app/alerts.py` webhook/email · `app/watcher.py` watch job · `app/registry.py` providers from settings

## Status
- [x] Phase 1 — core search engine
- [x] Phase 2 — API, DB (Alembic), cache, watchlist, alerts, UI
- [ ] Phase 3 — real data check (needs `APIFY_TOKEN` + a VIN listed on Copart now)
- [ ] Phase 4 — accounts, plans, Stripe, saved searches
- [ ] Phase 5 — Docker, logging, rate limits, CI, deploy guide

## Next tasks
- Phase 3: capture real fixtures `tests/fixtures/copart_item.json` / `iaai_item.json`, extend `FIELD_KEYS`.
