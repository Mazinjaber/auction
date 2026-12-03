"""FastAPI app: routes, lifespan (DB + providers + scheduler)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import auth, billing, features
from app.aggregator import search_all
from app.auth import current_user, get_app_settings, get_session
from app.cache import get_cached, set_cached
from app.config import Settings, get_settings
from app.db import (
    BulkJob,
    IndexedListing,
    SavedSearch,
    User,
    WatchedVin,
    history_for,
    make_engine,
    make_sessionmaker,
    record_sightings,
    run_migrations,
    utcnow,
    watch_summaries,
)
from app.decoder import decode_vin
from app.history import record_history
from app.indexer import IndexProvider, crawl_publicsurplus, store_index
from app.joblock import single_instance
from app.logging_setup import configure_logging
from app.models import Lot
from app.plans import ensure_can_add, ensure_search_quota, limits_for, log_search, usage
from app.ratelimit import RateLimiter, client_ip, enforce
from app.registry import build_providers
from app.reminders import send_sale_reminders
from app.saved_searches import run_saved_searches
from app.vin import clean_vin, validate_vin
from app.watcher import check_watchlist, job_kwargs

log = logging.getLogger("app")
access_log = logging.getLogger("app.access")
STATIC_DIR = Path(__file__).parent / "static"


# --- schemas -------------------------------------------------------------------


class WatchIn(BaseModel):
    vin: str = Field(min_length=1, max_length=40)
    note: str | None = Field(default=None, max_length=500)


class MeUpdate(BaseModel):
    alert_webhook_url: str | None = Field(default=None, max_length=500)


class AdminPlanIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    plan: Literal["free", "pro"]


class SavedSearchIn(BaseModel):
    make: str = Field(min_length=1, max_length=60)
    model: str | None = Field(default=None, max_length=60)
    year_min: int | None = Field(default=None, ge=1900, le=2100)
    year_max: int | None = Field(default=None, ge=1900, le=2100)
    max_bid: float | None = Field(default=None, ge=0, le=10_000_000)

    @model_validator(mode="after")
    def _years(self) -> SavedSearchIn:
        if self.year_min and self.year_max and self.year_min > self.year_max:
            raise ValueError("year_min must be <= year_max")
        return self


# --- helpers -------------------------------------------------------------------


def _check_validated(raw: str, settings: Settings) -> tuple[str, str | None]:
    ok, vin, problem = validate_vin(raw, settings.require_check_digit)
    if not ok:
        raise HTTPException(status_code=422, detail=problem)
    return vin, problem


def validate_webhook_url(url: str) -> str:
    """Only public https URLs: stops users pointing alerts at internal services (SSRF)."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        raise HTTPException(status_code=422, detail="Webhook URL must start with https://")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise HTTPException(status_code=422, detail="Webhook URL must be a public address.")
    try:
        if not ipaddress.ip_address(host).is_global:
            raise HTTPException(status_code=422, detail="Webhook URL must be a public address.")
    except ValueError:
        pass  # a hostname, not an IP literal
    return url


# --- app factory ---------------------------------------------------------------


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)
    if settings.sentry_dsn:
        import sentry_sdk

        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            environment=settings.environment,
            traces_sample_rate=settings.sentry_traces_sample_rate,
            send_default_pii=False,
        )
        log.info("Sentry enabled")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.auto_migrate:
            await asyncio.to_thread(run_migrations, settings.database_url)
        engine = make_engine(settings.database_url)
        app.state.engine = engine
        app.state.session_factory = make_sessionmaker(engine)
        app.state.providers = build_providers(settings)
        for p in app.state.providers:  # index-backed sources read our own database
            if isinstance(p, IndexProvider):
                p.session_factory = app.state.session_factory
        app.state.http = httpx.AsyncClient(timeout=20)
        app.state.scheduler = None
        app.state.watch_lock = asyncio.Lock()  # manual + scheduled checks never overlap
        app.state.saved_lock = asyncio.Lock()
        app.state.bulk_tasks = set()
        await asyncio.to_thread(_fail_interrupted_bulk_jobs, app.state.session_factory)
        if not app.state.providers:
            log.warning("No auction sources enabled. Set APIFY_TOKEN or ENABLE_MOCK_PROVIDER=true.")
        if settings.enable_scheduler:
            scheduler = AsyncIOScheduler(timezone="UTC")
            scheduler.add_job(
                _scheduled_watch_job,
                "interval",
                minutes=settings.watch_interval_minutes,
                args=[app],
                **job_kwargs("watchlist"),
            )
            if settings.fast_check_minutes > 0:
                scheduler.add_job(
                    _scheduled_fast_watch,
                    "interval",
                    minutes=settings.fast_check_minutes,
                    args=[app],
                    **job_kwargs("watchlist_fast"),
                )
            scheduler.add_job(
                _scheduled_saved_job,
                "interval",
                minutes=settings.saved_search_interval_minutes,
                args=[app],
                **job_kwargs("saved_searches"),
            )
            if settings.enable_publicsurplus:
                empty = await asyncio.to_thread(_index_is_empty, app.state.session_factory)
                # NB: passing next_run_time=None to APScheduler means "paused", so only pass
                # it when we want an early first run (empty index); otherwise use the interval.
                first_run = {"next_run_time": utcnow() + timedelta(minutes=1)} if empty else {}
                scheduler.add_job(
                    _scheduled_index,
                    "interval",
                    minutes=settings.publicsurplus_interval_minutes,
                    args=[app],
                    **first_run,
                    **job_kwargs("index_publicsurplus"),
                )
            scheduler.add_job(
                _scheduled_reminders,
                "interval",
                minutes=settings.reminder_interval_minutes,
                args=[app],
                **job_kwargs("sale_reminders"),
            )
            scheduler.start()
            app.state.scheduler = scheduler
        log.info("started with sources: %s", [p.name for p in app.state.providers])
        try:
            yield
        finally:
            if app.state.scheduler:
                app.state.scheduler.shutdown(wait=False)
            for p in app.state.providers:
                await p.aclose()
            await app.state.http.aclose()
            engine.dispose()

    app = FastAPI(title=settings.app_name, version="0.5.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.search_user_limiter = RateLimiter(settings.rate_limit_search_per_minute_user)
    app.state.search_ip_limiter = RateLimiter(settings.rate_limit_search_per_minute_ip)
    app.state.auth_limiter = RateLimiter(settings.rate_limit_auth_per_minute_ip)

    @app.middleware("http")
    async def request_log(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            if request.url.path != "/health":
                access_log.info(
                    "%s %s %s",
                    request.method,
                    request.url.path,
                    status,
                    extra={
                        "request_id": request_id,
                        "status": status,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                        "client_ip": client_ip(request),
                    },
                )

    @app.api_route("/health", methods=["GET", "HEAD"])
    async def health(request: Request) -> JSONResponse:
        db_ok = True
        try:
            await asyncio.to_thread(_ping_db, request.app.state.engine)
        except Exception as exc:  # noqa: BLE001
            log.error("health: database check failed: %s", type(exc).__name__)
            db_ok = False
        body = {
            "ok": db_ok,
            "db": "ok" if db_ok else "error",
            "sources": [p.name for p in request.app.state.providers],
        }
        return JSONResponse(body, status_code=200 if db_ok else 503)

    @app.api_route("/ping", methods=["GET", "HEAD"], include_in_schema=False)
    async def ping() -> dict[str, bool]:
        """Liveness only (no database). Use this for keep-awake pings and platform health checks
        so a sleeping serverless database (e.g. Neon) isn't woken every few seconds."""
        return {"ok": True}

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker() -> FileResponse:
        # Served from the site root so it can show notifications for the whole site.
        return FileResponse(
            STATIC_DIR / "sw.js",
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
        )

    @app.get("/manifest.webmanifest", include_in_schema=False)
    async def manifest() -> FileResponse:
        return FileResponse(STATIC_DIR / "manifest.webmanifest",
                            media_type="application/manifest+json")  # fmt: skip

    @app.get("/icons/{name}", include_in_schema=False)
    async def icon(name: str) -> FileResponse:
        if name not in ("icon-192.png", "icon-512.png", "apple-touch-icon.png"):
            raise HTTPException(status_code=404)
        return FileResponse(STATIC_DIR / "icons" / name, media_type="image/png",
                            headers={"Cache-Control": "public, max-age=86400"})  # fmt: skip

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    api = APIRouter(prefix="/api")

    # --- account ---------------------------------------------------------------

    @api.get("/me")
    def me(
        user: User = Depends(current_user),
        session: Session = Depends(get_session),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        return {
            "user": user.to_dict(),
            "usage": usage(session, user, cfg),
            "billing_enabled": bool(cfg.stripe_secret_key and cfg.stripe_price_id_pro),
            "allowed_states": sorted(cfg.allowed_state_set),
        }

    @api.patch("/me")
    def update_me(
        body: MeUpdate,
        user: User = Depends(current_user),
        session: Session = Depends(get_session),
    ) -> dict[str, Any]:
        url = (body.alert_webhook_url or "").strip()
        user.alert_webhook_url = validate_webhook_url(url) if url else None
        session.commit()
        return user.to_dict()

    # --- search ----------------------------------------------------------------

    def search_rate_limit(request: Request, user: User = Depends(current_user)) -> User:
        enforce(request.app.state.search_ip_limiter, client_ip(request), "searches from your IP")
        if not user.is_admin:
            enforce(request.app.state.search_user_limiter, f"user:{user.id}", "searches")
        return user

    @api.get("/search")
    async def search(
        request: Request,
        vin: str = Query(..., max_length=40),
        fresh: bool = False,
        user: User = Depends(search_rate_limit),
        session: Session = Depends(get_session),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        vin, warning = _check_validated(vin, cfg)
        if not fresh:
            cached = get_cached(session, vin, cfg.cache_minutes)
            if cached:  # cached answers are free: they don't count toward the daily limit
                lots = [Lot.from_dict(x) for x in cached.get("lots", [])]
                record_history(session, vin, lots)  # first: it can restore remembered photos
                new = record_sightings(session, user.id, vin, lots)
                return {
                    **cached,
                    "lots": [lot.to_dict() for lot in lots],
                    "history": history_for(session, user.id, vin),
                    "new_lot_keys": [lot.key for lot in new],
                    "cached": True,
                }

        ensure_search_quota(session, user, cfg)
        providers = request.app.state.providers
        vehicle, result = await asyncio.gather(
            decode_vin(vin, client=request.app.state.http, timeout_s=cfg.nhtsa_timeout_s),
            search_all(providers, vin, cfg.search_timeout_s, states=cfg.allowed_state_set),
        )
        log_search(session, user, vin)
        record_history(session, vin, result.lots)  # first: it can restore remembered photos
        new_lots = record_sightings(session, user.id, vin, result.lots)
        payload = {
            "vin": vin,
            "found": len(result.lots),
            "lots": [lot.to_dict() for lot in result.lots],
            "sources": [s.to_dict() for s in result.sources],
            "vehicle": vehicle,
            "vin_warning": warning,
        }
        # Only cache complete answers: a failed source should be retried next time.
        if providers and all(s.ok for s in result.sources):
            set_cached(session, vin, payload)
        return {
            **payload,
            "history": history_for(session, user.id, vin),
            "new_lot_keys": [lot.key for lot in new_lots],
            "cached": False,
        }

    # --- watchlist -------------------------------------------------------------

    @api.get("/watchlist")
    def list_watchlist(
        user: User = Depends(current_user), session: Session = Depends(get_session)
    ) -> list[dict[str, Any]]:
        rows = list(
            session.scalars(
                select(WatchedVin)
                .where(WatchedVin.user_id == user.id)
                .order_by(WatchedVin.created_at.desc())
            )
        )
        summaries = watch_summaries(session, user.id, [row.vin for row in rows])
        return [{**row.to_dict(), "summary": summaries.get(row.vin)} for row in rows]

    @api.post("/watchlist", status_code=201)
    def add_watch(
        body: WatchIn,
        user: User = Depends(current_user),
        session: Session = Depends(get_session),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        vin, _ = _check_validated(body.vin, cfg)
        if session.scalar(
            select(WatchedVin).where(WatchedVin.user_id == user.id, WatchedVin.vin == vin)
        ):
            raise HTTPException(status_code=409, detail=f"{vin} is already on your watchlist.")
        count = session.scalar(
            select(func.count(WatchedVin.id)).where(WatchedVin.user_id == user.id)
        )
        ensure_can_add(count, limits_for(user, cfg).max_watched, "watched VINs", user.plan)
        row = WatchedVin(user_id=user.id, vin=vin, note=(body.note or "").strip() or None)
        session.add(row)
        try:
            session.commit()
        except IntegrityError as exc:  # race with a parallel request
            session.rollback()
            raise HTTPException(status_code=409, detail=f"{vin} is already watched.") from exc
        return row.to_dict()

    @api.delete("/watchlist/{vin}", status_code=204)
    def remove_watch(
        vin: str, user: User = Depends(current_user), session: Session = Depends(get_session)
    ) -> None:
        row = session.scalar(
            select(WatchedVin).where(
                WatchedVin.user_id == user.id, WatchedVin.vin == clean_vin(vin)
            )
        )
        if row is None:
            raise HTTPException(status_code=404, detail="VIN is not on your watchlist.")
        session.delete(row)
        session.commit()

    @api.post("/watchlist/check")
    async def check_now(
        request: Request,
        user: User = Depends(current_user),
        session: Session = Depends(get_session),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        if user.is_admin:  # admin runs the full job for everyone
            return {"new_lots_per_vin": await _run_watch_job(request.app)}
        vins = list(session.scalars(select(WatchedVin.vin).where(WatchedVin.user_id == user.id)))
        ensure_search_quota(session, user, cfg, needed=len(vins))  # each VIN = one search
        for vin in vins:
            log_search(session, user, vin)
        return {"new_lots_per_vin": await _run_watch_job(request.app, user_id=user.id)}

    # --- saved searches --------------------------------------------------------

    @api.get("/saved-searches")
    def list_saved(
        user: User = Depends(current_user), session: Session = Depends(get_session)
    ) -> list[dict[str, Any]]:
        rows = session.scalars(
            select(SavedSearch)
            .where(SavedSearch.user_id == user.id)
            .order_by(SavedSearch.created_at.desc())
        )
        return [row.to_dict() for row in rows]

    @api.post("/saved-searches", status_code=201)
    def add_saved(
        body: SavedSearchIn,
        user: User = Depends(current_user),
        session: Session = Depends(get_session),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        count = session.scalar(
            select(func.count(SavedSearch.id)).where(SavedSearch.user_id == user.id)
        )
        ensure_can_add(count, limits_for(user, cfg).max_saved_searches, "saved searches", user.plan)
        row = SavedSearch(
            user_id=user.id,
            make=body.make.strip(),
            model=(body.model or "").strip() or None,
            year_min=body.year_min,
            year_max=body.year_max,
            max_bid=body.max_bid,
        )
        session.add(row)
        session.commit()
        return row.to_dict()

    def _own_saved(session: Session, user: User, search_id: int) -> SavedSearch:
        row = session.get(SavedSearch, search_id)
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="Saved search not found.")
        return row

    @api.delete("/saved-searches/{search_id}", status_code=204)
    def delete_saved(
        search_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)
    ) -> None:
        session.delete(_own_saved(session, user, search_id))
        session.commit()

    @api.post("/saved-searches/{search_id}/run")
    async def run_saved_now(
        search_id: int,
        request: Request,
        user: User = Depends(current_user),
        session: Session = Depends(get_session),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        _own_saved(session, user, search_id)
        ensure_search_quota(session, user, cfg)
        log_search(session, user, f"saved:{search_id}")
        app_ = request.app
        async with app_.state.saved_lock:
            result = await run_saved_searches(
                app_.state.settings,
                app_.state.providers,
                app_.state.session_factory,
                app_.state.http,
                only_id=search_id,
            )
        return result.get(search_id) or {"matches": [], "new": 0}

    # --- admin (API_KEY header only) ---------------------------------------------

    def require_admin(user: User = Depends(current_user)) -> User:
        if not user.is_admin:
            raise HTTPException(status_code=403, detail="Admin only.")
        return user

    @api.post("/admin/users/plan", dependencies=[Depends(require_admin)])
    def admin_set_plan(
        body: AdminPlanIn, session: Session = Depends(get_session)
    ) -> dict[str, Any]:
        """Set a customer's plan by hand (e.g. comp a Pro account without Stripe)."""
        target = session.scalar(select(User).where(User.email == body.email.strip().lower()))
        if target is None:
            raise HTTPException(status_code=404, detail="No user with that email.")
        target.plan = body.plan
        session.commit()
        return target.to_dict()

    @api.delete("/admin/users/{email}", status_code=204, dependencies=[Depends(require_admin)])
    def admin_delete_user(email: str, session: Session = Depends(get_session)) -> None:
        """Delete a user and (by cascade) their watchlist, history and saved searches."""
        target = session.scalar(select(User).where(User.email == email.strip().lower()))
        if target is None:
            raise HTTPException(status_code=404, detail="No user with that email.")
        if target.is_admin:
            raise HTTPException(status_code=400, detail="The admin account can't be deleted.")
        session.delete(target)
        session.commit()

    app.include_router(auth.router)
    app.include_router(billing.router)
    app.include_router(features.router)
    app.include_router(api)
    return app


def _ping_db(engine: Any) -> None:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))


async def _scheduled_watch_job(app: FastAPI) -> None:
    with single_instance(app.state.engine, "watchlist") as got:
        if got:
            await _run_watch_job(app)
        else:
            log.info("watchlist job running on another instance; skipping")


def _fail_interrupted_bulk_jobs(session_factory: Any) -> None:
    """Bulk jobs run in-process; a restart interrupts them. Mark them so users can rerun."""
    with session_factory() as session:
        session.execute(
            update(BulkJob)
            .where(BulkJob.status.in_(("queued", "running")))
            .values(status="failed", error="Interrupted by a server restart. Please run it again.")
        )
        session.commit()


def _index_is_empty(session_factory: Any) -> bool:
    with session_factory() as session:
        return session.scalar(select(func.count(IndexedListing.id))) == 0


async def run_publicsurplus_index(app: FastAPI) -> dict[str, int]:
    cfg = app.state.settings
    states = [s.strip().lower() for s in cfg.publicsurplus_states.split(",") if s.strip()]
    lots = await crawl_publicsurplus(states, delay_s=cfg.publicsurplus_delay_s)
    with app.state.session_factory() as session:
        stats = store_index(session, "publicsurplus", lots)
    log.info("publicsurplus index updated: %s", stats)
    return stats


async def _scheduled_index(app: FastAPI) -> None:
    with single_instance(app.state.engine, "index_publicsurplus") as got:
        if got:
            await run_publicsurplus_index(app)


async def _scheduled_reminders(app: FastAPI) -> None:
    with single_instance(app.state.engine, "sale_reminders") as got:
        if got:
            await send_sale_reminders(app.state.settings, app.state.session_factory, app.state.http)


async def _scheduled_fast_watch(app: FastAPI) -> None:
    """Every few minutes: watched VINs on the free sources only (new listings show up fast)."""
    fast = [p for p in app.state.providers if p.fast_ok]
    if not fast or app.state.watch_lock.locked():
        return  # nothing free to check, or the full check is running right now
    with single_instance(app.state.engine, "watchlist_fast") as got:
        if not got:
            return
        async with app.state.watch_lock:
            await check_watchlist(
                app.state.settings, fast, app.state.session_factory, app.state.http
            )


async def _scheduled_saved_job(app: FastAPI) -> None:
    with single_instance(app.state.engine, "saved_searches") as got:
        if got:
            await _run_saved_job(app)
        else:
            log.info("saved-search job running on another instance; skipping")


async def _run_watch_job(app: FastAPI, user_id: int | None = None) -> dict[str, int]:
    async with app.state.watch_lock:
        return await check_watchlist(
            app.state.settings,
            app.state.providers,
            app.state.session_factory,
            app.state.http,
            user_id=user_id,
        )


async def _run_saved_job(app: FastAPI) -> None:
    async with app.state.saved_lock:
        await run_saved_searches(
            app.state.settings, app.state.providers, app.state.session_factory, app.state.http
        )


app = create_app()
