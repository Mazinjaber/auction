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
11. Only `vin_match == "exact"` lots are alerted on / reminded. "partial" (masked VIN) and
    "web" (web mentions) are shown separately. Verify partials via `full_vin_for`.
12. Scrapling is pinned (`scrapling[fetchers]==0.5.2`); only its HTTP fetcher is used (no browser).
13. Test fixtures must not contain personal data (strip seller names/emails/phones).
14. `vehicle_history` is shared (public auction data only, never user info). Per-user data stays
    in `lot_sightings` / `watched_vins`.
15. Bulk jobs run in-process; startup marks interrupted jobs failed so users can rerun them.
16. Index crawlers must be polite: honor robots.txt, pause between requests, only fetch
    listing pages. An empty crawl never deactivates the index (site down != no listings).
17. `ALLOWED_STATES` (live: `TX`) limits every search: narrow sources where supported, then
    `aggregator.filter_region` drops lots located elsewhere (unknown location kept).
18. The live server has 512 MB RAM: cap fetched pages (`MAX_PAGE_BYTES`), avoid DOM trees for
    arbitrary pages, keep concurrency low. Check Render events for `oomKilled` after changes.
19. Never pass `next_run_time=None` to APScheduler `add_job` (it means "paused"). After a
    deploy, check `GET /api/admin/jobs`: every job must have a next run time.
20. Web push only to real push services (`features.PUSH_HOST_SUFFIXES`): the server POSTs to
    the browser-given endpoint. Fast check uses only `Provider.fast_ok` sources ($0 when empty:
    measured from Apify run costs). GovDeals is NOT free (~$0.015/run), keep it out.

## Layout
- `app/main.py` app factory `create_app(settings)`, lifespan, middleware, routes
- `app/vin.py` VIN clean/validate/match · `app/normalize.py` raw → `Lot` (`FIELD_KEYS`)
- Photos: `normalize.pick_photos` + `clean_image_url` (galleries before thumbnails, https fix,
  IAAI resized to 640x480 and numbered ~I1~..~I11~, never Copart HD ~650 KB). `Lot.photos` list.
- `app/aggregator.py` parallel `search_all` / `search_keywords_all` · `app/decoder.py` NHTSA decode
- `app/db.py` models + `record_sightings` / `history_for` · `app/cache.py` search cache
- `app/alerts.py` webhook/email · `app/watcher.py` watch job · `app/saved_searches.py`
- `app/auth.py` signup/login/JWT, `current_user` (API_KEY header = admin) · `app/plans.py` limits
- `app/billing.py` Stripe REST via httpx + webhook signature check
- `app/ratelimit.py` in-memory limiter · `app/logging_setup.py` text/JSON logs · `app/joblock.py`
- `app/features.py` routes: VIN report, cost estimate, bulk jobs, alert channels, Telegram webhook
- `app/history.py` shared VIN history · `app/costs.py` fee tiers + state-to-state transport
- `app/bulk.py` background bulk jobs + CSV · `app/notify.py` all channels · `app/reminders.py`
- `app/webpush.py` built-in notifications (VAPID keys in `app_kv`, devices in `push_subscriptions`)
  + `app/static/sw.js` (service worker) and `manifest.webmanifest` (iPhone home-screen app)
- `app/indexer.py` our own VIN index: Public Surplus crawler (Scrapling) + `IndexProvider`
- `app/providers/websweep.py` web-wide VIN search (Firecrawl/Brave discovery + Scrapling verify)
- `app/providers/bidcars.py` bid.cars via Scrapling (VIN lookup + `full_vin_for` verifier)
- `app/registry.py` providers from settings (+ `EXTRA_APIFY_SOURCES` JSON list) · `app/static/index.html` the whole UI (vanilla JS)

## Status
- [x] Phase 1: core search engine
- [x] Phase 2: API, DB (Alembic), cache, watchlist, alerts, UI
- [x] Phase 3: real data. Copart (memo23, VIN prefix), IAAI + Copart full VINs via bid.cars
      (Scrapling), HiBid, GovDeals, Copart Canada; partial matches verified via bid.cars.
- [x] Phase 4: accounts (argon2 + JWT), plans (402/429), Stripe test mode, saved searches, UI
- [x] Deployed (free): Render + Neon, see "Live deployment"
- [x] Features: VIN history & price report, landed-cost calculator, bulk VIN search,
      alerts via ntfy push / Telegram / SMS + 24h sale reminders (migration 0003)
- [x] Texas-only region, web-wide search, Manheim, Public Surplus index, per-source timeouts,
      password reset, HEAD for uptime monitors; bid.cars verified from Render
- [x] Phase 5: Dockerfile (non-root), compose (api + postgres), JSON logs, /health DB check,
      Sentry, rate limits, Postgres job lock, GitHub Actions CI, DigitalOcean deploy guide
- [x] Dashboard redesign (which auction has the car, sale countdowns) + real photos: galleries,
      Public Surplus photos, duplicate lots merged (`Lot.fill_missing`), history keeps old photos
- [x] Watchlist dashboard: `GET /api/watchlist` adds `summary` per VIN (`db.watch_summaries`, the
      user's own sightings only), "Watch this car" toggle, live "Updated X ago", loading skeletons

## Live deployment
- App: https://auction-vin-finder.onrender.com (Render free web service `srv-dc74n2k9v7es73acn0a0`,
  region virginia, Docker, health check `/ping`, auto-deploy on push to `main`)
- Database: Neon, database `auction` (role `auction_app`) inside the Vercel-managed Neon project
  `neon-violet-pebble` (us-east-1). Its `neondb` database belongs to another app: never touch it.
  DATABASE_URL uses the direct (non `-pooler`) host because the job lock needs session advisory locks.
- Secrets live in Render's environment (JWT_SECRET and API_KEY were generated by Render).
- Admin tasks: `X-API-Key` + `/api/admin/users/plan`, `DELETE /api/admin/users/{email}`,
  `/api/auth/admin-reset-link`, `/api/admin/index` (+ POST `/api/admin/index/publicsurplus`),
  `/api/admin/jobs` (background jobs + next run).
- Keep-awake: UptimeRobot pings `/ping` every 5 minutes.
- Region: `ALLOWED_STATES=TX` (Texas only). Web search on (`WEB_SEARCH_API_KEY`, Firecrawl).
- Watchlist: full check every 3 hours (`WATCH_INTERVAL_MINUTES=180`), fast check every 10 min
  (`FAST_CHECK_MINUTES`, free sources). Public Surplus crawl every 2 hours (env 120).
- Built-in notifications (Web Push) for phone + laptop; ntfy push also available.
- Demo source off in production (`ENABLE_MOCK_PROVIDER=false`). Phone push alerts are urgent.
- SMS: code ready (Twilio, Pro/admin only); waiting on the owner's Twilio toll-free number +
  verification and `TWILIO_*` env vars on Render.

## Next tasks
1. Owner setup (no code needed): Twilio toll-free number + `TWILIO_*` (SMS), Telegram bot
   (`TELEGRAM_*` + POST /api/admin/telegram/setup), Stripe test keys, SMTP (emails + resets).
2. Email verification on signup (needs SMTP).
3. Move rate limits to Redis if running more than 1 instance.
4. Replace scraper providers with a licensed data feed before charging customers (README legal note).
