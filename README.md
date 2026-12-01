# Auction VIN Finder

Enter a VIN and search **every enabled car auction source at once** (Copart and IAAI via Apify,
more later). See every listing for that VIN, the decoded vehicle (NHTSA), a history of every lot
ever seen, and **watch** VINs to get an alert (Discord/Slack webhook or email) when a new listing appears.

> **Status:** Phase 1 (search engine) and Phase 2 (API, DB, watchlist, alerts, UI) are done.
> Phase 3 (real data check) needs an `APIFY_TOKEN`. See `CLAUDE.md` for the roadmap.

## Quick start (local, no keys needed)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # ENABLE_MOCK_PROVIDER=true is on by default
uvicorn app.main:app --reload
```

Open http://localhost:8000 and search the demo VIN `1HGCM82633A004352`.

Run the tests and the linter:

```bash
pytest -q
ruff check .
```

Phase 1 smoke test (no server): `python -m scripts.demo_search`

## API

| Method | Path | What it does |
|---|---|---|
| GET | `/health` | `{ok, sources:[names]}` |
| GET | `/api/search?vin=...&fresh=false` | Validate VIN (422 if invalid) → decode + search all sources in parallel → record sightings → `{vin, found, lots, sources, vehicle, vin_warning, history, new_lot_keys, cached}` |
| GET | `/api/watchlist` | List watched VINs |
| POST | `/api/watchlist` | Body `{vin, note?}` → 201; 409 if already watched; 422 if invalid |
| DELETE | `/api/watchlist/{vin}` | 204; 404 if not watched |
| POST | `/api/watchlist/check` | Run the watch job now → `{new_lots_per_vin}` |
| GET | `/` | The web UI |

If `API_KEY` is set, every `/api/*` call needs the header `X-API-Key`. Interactive docs: `/docs`.

## How it works

- **Providers** (`app/providers/`): every source implements `Provider.search(vin)`. Routes never
  call a source directly. `ApifyProvider` runs any Apify actor with a JSON input template.
- **Aggregator** (`app/aggregator.py`): runs all providers in parallel with a timeout each.
  A failing source never breaks the search; you get a per-source status instead.
- **VIN matching** (`app/vin.py`): exact match, or a masked match (`* # ? _`) when positions 1–11
  are visible and every visible character agrees.
- **Cache**: successful searches are cached per VIN for `CACHE_MINUTES` (stored in the DB so all
  workers share it). Searches where any source failed are not cached. `?fresh=true` skips it.
- **Watcher**: every `WATCH_INTERVAL_MINUTES`, each watched VIN is re-searched one at a time;
  new lots trigger an alert on every configured channel.

## Configuration

All settings live in `.env` — see `.env.example` (every setting is listed and commented).

## Real-data checklist (Phase 3)

1. Put your `APIFY_TOKEN` in `.env`.
2. Search a VIN that is listed on Copart right now; each source pill should be green with a count.
3. If a source returns 0 lots, check the actor input schema and fix `*_INPUT_TEMPLATE`.

## Legal note

Copart's and IAAI's terms of use restrict scraping. Scraper-based sources are fine for
prototyping, but **move to a licensed data broker or official partner feed before charging
customers.**
