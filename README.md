# Auction VIN Finder

Enter a VIN and search **every enabled car auction source at once** (Copart and IAAI via Apify;
more can be added). You see every listing for that VIN, the decoded vehicle (free NHTSA API), and a
history of every lot you've seen. You can **watch** VINs and **save searches** (year/make/model/max bid)
to get an alert (Discord/Slack webhook or email) when a new listing appears. It has accounts, Free/Pro
plans with Stripe billing, and a Docker setup ready to deploy.

> **Status:** Built, deployed and verified live at https://auction-vin-finder.onrender.com.
> Real VIN lookups verified on Copart, IAAI (via bid.cars), HiBid, GovDeals, Manheim public
> lanes, Public Surplus and the open web. Live site is limited to Texas (`ALLOWED_STATES=TX`).
> Waiting on the owner: Twilio (SMS), Telegram bot, Stripe keys, SMTP (email).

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
| GET | `/api/vin/{vin}/report` | VIN history & price report (free: 3 latest entries, Pro: all) |
| GET/POST | `/api/estimate/config`, `/api/estimate` | Landed-cost calculator: `{source, bid, location, to_state, ...}` → breakdown + total |
| POST | `/api/bulk` | Pro: `{vins: "pasted text" \| [..]}` → 202 job (runs in the background) |
| GET | `/api/bulk`, `/api/bulk/{id}`, `/api/bulk/{id}/csv` | Bulk jobs, progress + results, CSV download |
| PATCH | `/api/me/alerts` | `{phone, sale_reminders}` |
| GET | `/api/me/alerts/channels` | Which alert channels this server supports |
| POST/DELETE | `/api/me/ntfy`, `/api/me/telegram/link`, `/api/me/telegram` | Turn phone push / Telegram on or off |
| POST | `/api/me/test-alert` | Send a sample alert to every channel you set up |
| POST | `/api/telegram/webhook` | Telegram bot webhook (secret header checked) |
| POST | `/api/admin/telegram/setup` | Admin: point the Telegram bot at this server |
| POST | `/api/auth/forgot` | `{email}` → emails a reset link (same answer for any email) |
| POST | `/api/auth/reset` | `{token, password}` → new password + logged in (link works once, 1 hour) |
| POST | `/api/auth/admin-reset-link` | Admin: `{email}` → reset link to send a customer yourself |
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

## Features

- **VIN history & price report:** every listing any search has seen for a VIN (auction, lot,
  sale date, top bid seen, location, damage, title, odometer), shared across users because it's
  public auction data. Free plan sees the 3 latest entries; Pro sees all.
- **Landed-cost calculator:** "Estimate total cost" on every listing. Bid + auction fee
  (simplified Copart/IAAI tiers) + buyer's premium (HiBid/GovDeals) + transport city-to-city
  (Texas yards/metros) or between US states (`TRANSPORT_*` rates; same city = minimum tow) + other fees + tax + export shipping. Every number is editable.
- **Bulk VIN search (Pro):** paste up to `BULK_MAX_VINS_PRO` VINs; runs in the background
  (`BULK_CONCURRENCY` at a time), uses the cache, results table + CSV download.
- **Built-in notifications (Web Push):** pop-ups on your phone and laptop straight from the
  site, even when it's closed; every device you turn on gets every alert. iPhone/iPad: Add to
  Home Screen first (Apple allows web push only for home-screen apps, iOS 16.4+). Push keys
  are created automatically and kept in the database.
- **Fast check:** every `FAST_CHECK_MINUTES` (10) watched VINs are also checked on the sources
  that cost $0 when nothing is new (bid.cars = Copart + IAAI, Public Surplus, Manheim), so new
  listings alert within minutes; the full check (all sources) runs every `WATCH_INTERVAL_MINUTES`.
- **Alerts:** Discord/Slack webhook, email, **phone push via ntfy** (free app, no account),
  **Telegram**, **SMS via Twilio** (Pro). Plus a **"sale within 24 hours" reminder** for
  confirmed lots of watched VINs (each lot reminded once).

### Setting up Telegram alerts (free, 5 minutes)
1. In Telegram, message **@BotFather** → `/newbot` → copy the token and the bot username.
2. Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME` (no @) and a long random
   `TELEGRAM_WEBHOOK_SECRET` in Render's environment.
3. Once deployed, run (with your admin key):
   `curl -X POST https://<your-app>/api/admin/telegram/setup -H "X-API-Key: <API_KEY>" -H "Content-Type: application/json" -d '{}'`
4. Users tap **Connect Telegram** in Account → **Start** in the bot chat.

### Setting up SMS (paid)
Create a Twilio account and phone number, then set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`
and `TWILIO_FROM_NUMBER`. Only Pro users get SMS (you pay per message).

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

## Sources (tested with real VINs, 2026-12-01)

Every source is searched at the same time; a slow or failing one never blocks the others.
A VIN search has no location filter, so each source covers **all of its yards / states**.

| Source | Covers | How it finds a VIN | Cost per search |
|---|---|---|---|
| `copart` | Copart USA, all yards + partner (offsite) lots | Apify `memo23/copart-scraper`, first 11 VIN characters | ~$0.009–0.02 |
| `copart_ca` | Copart Canada | same actor, Canadian site | ~$0.009 |
| `bidcars` | **Copart + IAAI with full VINs**, incl. lots sold in recent weeks | **Scrapling** (free): bid.cars VIN search → lot page | free |
| `hibid` | Thousands of local/independent auction houses (HiBid) | Apify `parseforge/hibid-scraper`, text search | ~$0.03 |
| `manheim` | **Manheim public auctions** (the lanes of up to 23 locations open to the public; no login) | Apify `recordsdata/manheim-scraper`, VIN lookup | $0 if not found, ~$0.022 if found |
| `govdeals` | Government fleet vehicles, all states | Apify `scrapersdelight/govdeals-auction-scraper`, keyword search | ~$0.005 |
| `publicsurplus` | **Government surplus vehicles** on Public Surplus: Texas Facilities Commission (incl. TxDOT), cities (e.g. Houston, El Paso), counties, school districts. States set by `PUBLICSURPLUS_STATES` (default `tx`) | Its search can't find VINs, so **Scrapling crawls the vehicle listings every 6 hours** and we index the VINs; lookups hit our own index | free |
| `web` (needs key) | **The whole web**: history sites, dealer ads, marketplaces, forums, mirrors | Search API (Firecrawl/Brave) finds pages with the exact VIN, **Scrapling** opens each one and confirms the VIN is on it | 2 Firecrawl credits (free tier ≈ 500 searches/month) |
| `iaai` (off) | IAAI direct | Apify `crawloop/iaai-scraper` | never found a VIN in tests, so off; bid.cars covers IAAI |

**About $0.05–0.07 per fresh VIN search** with everything on; the cache makes repeats free.
Turn sources on/off in `.env` (`ENABLE_*`, `EXTRA_APIFY_SOURCES`).

**Exact vs possible matches.** Copart and IAAI hide the last 6 VIN characters publicly
(`1FM5K8F85EG******`). Those first 11 characters only identify model, year and factory, so
such a result may be a different car. The app checks every such "partial" result against
bid.cars: same full VIN → shown as an exact match; different VIN → removed; not on bid.cars
yet (it lists Copart lots only close to their sale date) → shown separately as a **possible
match**. Watchlist alerts go out only for exact matches.

**Texas salvage coverage:** Copart (every Texas yard), IAAI (Texas branches, via bid.cars),
Manheim public lanes, HiBid and GovDeals (Texas cities/counties/auction houses), and Public
Surplus (State of Texas incl. TxDOT, cities, counties). Online brokers (AutoBidMaster,
SalvageReseller, A Better Bid, Bid N Drive, eRepairables, SalvageBid) resell the same
Copart/IAAI cars, so they add no new vehicles. City police impound auctions (e.g. Houston,
San Antonio) are held in person with no online VIN list; the web search can still catch
impound vehicles that a city posts online.

**Web mentions** ("Found on the web") are pages that mention the exact VIN outside the
auctions we search directly. They can be old or not for sale, so they're shown separately,
never trigger "new listing" alerts, and appear in the history report as web mentions.
Set `WEB_SEARCH_API_KEY` (a Firecrawl key, `fc-...`) to turn this on.

**Not included (and why):** America's Auto Auction (AAA), ACV, OPENLANE/ADESA and Manheim's
dealer lanes are dealer-only wholesale auctions behind a login. We don't scrape behind logins;
the way in is a data/partner agreement with each company, which can then be added as a source.
Manheim publishes no bid or price before a sale, so Manheim lots show no bid. stat.vin, poctra, autoastat and SalvageBid
sit behind Cloudflare's browser check, which needs a real browser (too heavy for the free
server); Scrapling's `StealthyFetcher` can do it on a bigger server.

**No source can guarantee 100%:** listings appear and disappear hourly, dealer-only auctions
are closed, and some lots are never mirrored. The watchlist re-checks every hour to catch
new listings as they appear.

### Adding another auction

Add an entry to `EXTRA_APIFY_SOURCES` (JSON list) with `name`, `actor_id`, `input_template`
(use `{vin}` or `{vin11}`) and optionally `keyword_template` (`{query}`). No code change needed.
Test it first: take a VIN that is listed on that auction right now, search it, and also
search a different VIN. If both return the same lots, the actor ignores your input.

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
