# Auction VIN Finder

Enter a VIN and search **every enabled car auction source at once** (Copart and IAAI via Apify;
more can be added). You see every listing for that VIN, the decoded vehicle (free NHTSA API), and a
history of every lot you've seen. You can **watch** VINs and **save searches** (year/make/model/max bid)
to get an alert (Discord/Slack webhook or email) when a new listing appears. It has accounts, Free/Pro
plans with Stripe billing, and a Docker setup ready to deploy.

> **Status:** All 5 phases are built. Real Copart VIN lookup is verified. IAAI needs one check
> with a full VIN. See "Real-data findings" below and `CLAUDE.md` for the roadmap.

---

## Quick start (local, no keys needed)

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # ENABLE_MOCK_PROVIDER=true is on by default
uvicorn app.main:app --reload
```

Open http://localhost:8000, create an account, and search the demo VIN `1HGCM82633A004352`.

Tests and lint:

```bash
pytest -q
ruff check .
```

Phase 1 smoke test (no server): `python -m scripts.demo_search`

### With Docker (API + PostgreSQL)

```bash
docker compose up --build
```

Open http://localhost:8000. Migrations run automatically on start. The demo source is on unless you
set `ENABLE_MOCK_PROVIDER=false` in `.env`.

---

## API

All `/api/*` routes (except sign-up, login and the Stripe webhook) need `Authorization: Bearer <token>`.
The `X-API-Key: <API_KEY>` header acts as the admin user (unlimited, sees all watch jobs).
Interactive docs: `/docs`.

| Method | Path | What it does |
|---|---|---|
| GET | `/health` | `{ok, db, sources}`. 503 if the database is down |
| GET | `/ping` | `{ok}`. Liveness only, never touches the database (for keep-awake pings) |
| GET | `/` | Web UI |
| POST | `/api/auth/signup` | `{email, password}` → 201 `{access_token, user}`; 409 if the email exists |
| POST | `/api/auth/login` | `{email, password}` → `{access_token, user}`; 401 if wrong |
| GET | `/api/me` | Your account, plan, usage and limits |
| PATCH | `/api/me` | `{alert_webhook_url}` (public https only) |
| GET | `/api/search?vin=...&fresh=false` | Validate (422) → decode + search all sources in parallel → record history → `{vin, found, lots, sources, vehicle, vin_warning, history, new_lot_keys, cached}`. 429 on daily or rate limit |
| GET | `/api/watchlist` | Your watched VINs |
| POST | `/api/watchlist` | `{vin, note?}` → 201; 409 duplicate; 402 plan limit |
| DELETE | `/api/watchlist/{vin}` | 204; 404 if not watched |
| POST | `/api/watchlist/check` | Check your watched VINs now → `{new_lots_per_vin}` |
| GET | `/api/saved-searches` | Your saved searches |
| POST | `/api/saved-searches` | `{make, model?, year_min?, year_max?, max_bid?}` → 201; 402 if not on Pro |
| DELETE | `/api/saved-searches/{id}` | 204 |
| POST | `/api/saved-searches/{id}/run` | Run now → `{matches, new, baseline, sources}` |
| POST | `/api/billing/checkout` | → `{url}` Stripe Checkout for Pro |
| POST | `/api/billing/portal` | → `{url}` Stripe billing portal |
| POST | `/api/billing/webhook` | Stripe webhook (signature checked) |
| POST | `/api/admin/users/plan` | Admin (`X-API-Key`) only: `{email, plan: free|pro}` sets a plan by hand |
| DELETE | `/api/admin/users/{email}` | Admin only: deletes a user and all their data |

### Plans

| | Free | Pro |
|---|---|---|
| Watched VINs | 3 | unlimited |
| Searches per day | 10 | unlimited |
| Saved searches | — | unlimited |

Only real scraper runs count toward the daily limit. Repeat searches served from the cache
(`CACHE_MINUTES`) are free. All limits can be changed in `.env` (`-1` = unlimited, `0` = not allowed).

---

## How it works

- **Providers** (`app/providers/`): every source implements `Provider.search(vin)` (and optionally
  `search_keywords(query)`). Routes never call a source directly. `ApifyProvider` runs any Apify actor
  from a JSON input template.
- **Aggregator**: runs all providers in parallel, each with a timeout. A failing source never
  breaks the search; you get a per-source status (green/red pill in the UI).
- **VIN matching**: exact, or a *partial* match when the auction masks the end of the VIN
  (`* # ? _`) and positions 1–11 match. The UI labels partial matches.
- **Cache**: complete search results are cached per VIN in the database (shared by all users and
  instances). Results where any source failed are not cached. `?fresh=true` skips the cache.
- **Watcher / saved searches**: background jobs (APScheduler). A VIN watched by many users is searched
  once. On PostgreSQL an advisory lock makes sure only one app instance runs each job.
- **Alerts**: each user's own webhook and account email. The global `ALERT_WEBHOOK_URL` /
  `ALERT_EMAIL_TO` are for the admin only, so customers never see each other's VINs.
- **Security**: argon2 password hashes, JWT logins, login rate limit, per-user and per-IP search rate
  limits, Stripe signature checks, Stripe live keys refused unless allowed, the Apify token sent in a
  header (never in URLs or logs), and webhook URLs limited to public https addresses.

---

## Configuration

Every setting is in `.env.example` with a comment (a test makes sure none is missing).
Copy it to `.env` and fill in what you need. Never commit `.env`.

---

## Real-data findings (Phase 3, tested 2026-12-01)

| | Copart | IAAI |
|---|---|---|
| Actor | `memo23/copart-scraper` | `crawloop/iaai-scraper` |
| VIN lookup | ✅ verified: its `vin` field filters by full VIN or prefix | ⚠️ uses IAAI's search box: a **full** VIN should match, a partial VIN is ignored (not yet verified with a full VIN) |
| Run time | 10–25 s | 6–25 s |
| Cost per VIN search | $0.009 per run + $0.00075 per lot | ~$0.0025 per lot (start fee $0.00005) |

**About $0.012 per VIN search** for both sources (measured). The cache (`CACHE_MINUTES`)
makes repeat searches free.

What we learned:
- The first default actor (`spry_frame/iaai-copart-vehicle-auction-scraper`) **ignores keywords
  and search URLs** (it always returns the same newest lots), so it can't look up a VIN. Replaced.
- Every public listing hides the last 6 VIN characters (`1G1RD6S52GU******`). Results match on the
  first 11 and are labeled **partial VIN** in the UI.
- Apify fills any input field you leave out with the actor's default (memo23 defaults to Copart
  **UK**), so the templates set `"site": "us"` explicitly.
- Real raw items are saved in `tests/fixtures/copart_item.json` and `iaai_item.json`, with tests.

Still to verify: one full VIN of a car listed on IAAI right now (log in to IAAI, or look it up on
bid.cars, to see the full VIN).

### Switching or re-checking an actor

1. Read its input schema: `GET https://api.apify.com/v2/acts/<user>~<actor>/builds/default`
   (field `inputSchema`; check which values are real `default`s).
2. Put it in `.env` (`COPART_ACTOR_ID` + `COPART_INPUT_TEMPLATE`, same for IAAI) and search a VIN.
3. Test with one VIN that is listed and one keyword that is not. If both return the same lots,
   the actor is ignoring your input.
4. Save a raw item to `tests/fixtures/`, add new field names to `FIELD_KEYS`, and add a test.

---

## Deploy for free: Render + Neon (+ UptimeRobot)

Total cost **$0** (plus Apify usage, about $0.012 per search). Good for launch and testing.

**1. Database (Neon, free and doesn't expire)**
1. Sign up at https://neon.com (you can use GitHub) → **Create project** → Postgres 16, region US East (N. Virginia); set the same region in Render.
2. Click **Connect**, copy the connection string (`postgresql://...neon.tech/neondb?sslmode=require...`).

**2. App (Render, free web service)**
1. Sign up at https://render.com with GitHub and allow access to the `auction` repo.
2. **New → Blueprint** → pick `work7-bot/auction`. Render reads `render.yaml`.
3. Paste `DATABASE_URL` (from Neon) and `APIFY_TOKEN` (Apify console → Settings → Integrations) → **Apply**.
4. Wait for the build (about 3–5 minutes). Your app is at `https://auction-vin-finder-xxxx.onrender.com` with https.
5. Open it, **create your account**. Then in Render → Environment set `ALLOW_SIGNUP=false` if you don't want
   strangers signing up and running paid searches yet.

**3. Keep it awake (UptimeRobot, free)**
Render's free service sleeps after 15 minutes without traffic (the watchlist checker can't run while it sleeps,
and the first visit takes about a minute to wake it). Sign up at https://uptimerobot.com →
**New monitor → HTTP(s)** → URL `https://<your-app>.onrender.com/ping` → every **5 minutes**.
Use `/ping`, not `/health`: `/ping` doesn't wake the database, so Neon stays inside its free hours.

**Limits to know:** 512 MB RAM / 0.1 CPU (fine for this app), one free Neon project with 1 GB of storage,
and Render's 750 free hours a month (enough for one app running 24/7). When you have paying customers,
move to Render's Starter plan ($7/month, no sleep) or the DigitalOcean setup below.

---

## Deploy (paid): DigitalOcean App Platform + Managed PostgreSQL

1. **Push this repo to GitHub.** CI (`.github/workflows/ci.yml`) runs ruff, pytest, migrations on
   PostgreSQL, and a Docker build on every push.
2. **Create the app:** DigitalOcean → Apps → Create App → GitHub → pick the repo/branch. It finds the
   `Dockerfile`. (Or import `.do/app.yaml` after setting `OWNER/REPO`.)
3. **Add a database:** in the app, *Add Resource → Database → PostgreSQL 16*. Use a **Managed Database**
   (not the dev database) for production backups. This creates the `${db.DATABASE_URL}` variable.
4. **Service settings:** HTTP port `8000`, health check path **`/health`**. Start with 1 instance
   (the scheduler is safe with more thanks to the Postgres lock, but rate limits are per instance).
5. **Environment variables** (mark the secret ones *Encrypt*):

   | Variable | Value |
   |---|---|
   | `DATABASE_URL` | `${db.DATABASE_URL}` |
   | `PUBLIC_BASE_URL` | `${APP_URL}` (or your custom domain) |
   | `ENVIRONMENT` | `production` |
   | `LOG_FORMAT` | `json` |
   | `ENABLE_MOCK_PROVIDER` | `false` |
   | `JWT_SECRET` 🔒 | 48+ random chars: `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
   | `API_KEY` 🔒 | optional admin key (same command) |
   | `APIFY_TOKEN` 🔒 | your Apify token |
   | `STRIPE_SECRET_KEY` 🔒 | `sk_test_...` |
   | `STRIPE_WEBHOOK_SECRET` 🔒 | `whsec_...` (step 7) |
   | `STRIPE_PRICE_ID_PRO` | `price_...` |
   | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` 🔒, `SMTP_FROM` | for email alerts (optional) |
   | `SENTRY_DSN` 🔒 | optional error tracking |

6. **Deploy.** Migrations (`alembic upgrade head`) run automatically when the container starts.
   **HTTPS is on by default** (`https://<app>.ondigitalocean.app`); add a custom domain under
   *Settings → Domains* and DigitalOcean issues the certificate.
7. **Stripe (test mode):** create a Product with a recurring Price → `STRIPE_PRICE_ID_PRO`. Under
   *Developers → Webhooks* add endpoint `https://<your-app>/api/billing/webhook` with events
   `checkout.session.completed`, `customer.subscription.updated`, `customer.subscription.deleted`,
   and copy its signing secret → `STRIPE_WEBHOOK_SECRET`. Enable the *Customer portal* in Stripe
   settings. Test with card `4242 4242 4242 4242`.
8. **Check:** open `/health` (should show `"db": "ok"`), sign up, search, and watch the runtime logs.

---

## Legal note

**Copart's and IAAI's terms of use restrict scraping and automated access.** The Apify-based sources
are fine for prototyping and personal research, but **before charging customers, move to a licensed
data broker or an official partner/data feed** and review the terms with a lawyer. Thanks to the
`Provider` interface, a licensed feed is one new provider class.
