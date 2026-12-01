"""FastAPI app: routes, lifespan (DB + providers + scheduler)."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.aggregator import search_all
from app.cache import get_cached, set_cached
from app.config import Settings, get_settings
from app.db import (
    WatchedVin,
    history_for,
    make_engine,
    make_sessionmaker,
    record_sightings,
    run_migrations,
)
from app.decoder import decode_vin
from app.registry import build_providers
from app.vin import clean_vin, validate_vin
from app.watcher import check_watchlist, job_kwargs

log = logging.getLogger("app")
STATIC_DIR = Path(__file__).parent / "static"


# --- dependencies --------------------------------------------------------------


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def require_api_key(
    request: Request, x_api_key: str | None = Header(default=None, alias="X-API-Key")
) -> None:
    expected = request.app.state.settings.api_key
    if expected and not (x_api_key and secrets.compare_digest(x_api_key, expected)):
        raise HTTPException(status_code=401, detail="Missing or invalid X-API-Key header.")


# --- schemas -------------------------------------------------------------------


class WatchIn(BaseModel):
    vin: str = Field(min_length=1, max_length=40)
    note: str | None = Field(default=None, max_length=500)


# --- app factory ---------------------------------------------------------------


def _check_validated(raw: str, settings: Settings) -> tuple[str, str | None]:
    ok, vin, problem = validate_vin(raw, settings.require_check_digit)
    if not ok:
        raise HTTPException(status_code=422, detail=problem)
    return vin, problem


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.auto_migrate:
            await asyncio.to_thread(run_migrations, settings.database_url)
        engine = make_engine(settings.database_url)
        app.state.engine = engine
        app.state.session_factory = make_sessionmaker(engine)
        app.state.providers = build_providers(settings)
        app.state.http = httpx.AsyncClient(timeout=20)
        app.state.scheduler = None
        app.state.watch_lock = asyncio.Lock()  # manual + scheduled checks never overlap
        if not app.state.providers:
            log.warning("No auction sources enabled. Set APIFY_TOKEN or ENABLE_MOCK_PROVIDER=true.")
        if settings.enable_scheduler:
            scheduler = AsyncIOScheduler(timezone="UTC")
            scheduler.add_job(
                _run_watch_job,
                "interval",
                minutes=settings.watch_interval_minutes,
                args=[app],
                **job_kwargs(),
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

    app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)
    app.state.settings = settings

    @app.get("/health")
    async def health(request: Request) -> dict[str, Any]:
        return {"ok": True, "sources": [p.name for p in request.app.state.providers]}

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    api = APIRouter(prefix="/api", dependencies=[Depends(require_api_key)])

    @api.get("/search")
    async def search(
        request: Request,
        vin: str = Query(..., max_length=40),
        fresh: bool = False,
        session: Session = Depends(get_session),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        vin, warning = _check_validated(vin, cfg)
        if not fresh:
            cached = get_cached(session, vin, cfg.cache_minutes)
            if cached:
                return {**cached, "history": history_for(session, vin), "cached": True}

        providers = request.app.state.providers
        vehicle, result = await asyncio.gather(
            decode_vin(vin, client=request.app.state.http, timeout_s=cfg.nhtsa_timeout_s),
            search_all(providers, vin, cfg.search_timeout_s),
        )
        new_lots = record_sightings(session, vin, result.lots)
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
            "history": history_for(session, vin),
            "new_lot_keys": [lot.key for lot in new_lots],
            "cached": False,
        }

    @api.get("/watchlist")
    async def list_watchlist(session: Session = Depends(get_session)) -> list[dict[str, Any]]:
        rows = session.scalars(select(WatchedVin).order_by(WatchedVin.created_at.desc()))
        return [row.to_dict() for row in rows]

    @api.post("/watchlist", status_code=201)
    async def add_watch(
        body: WatchIn,
        session: Session = Depends(get_session),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        vin, _ = _check_validated(body.vin, cfg)
        if session.scalar(select(WatchedVin).where(WatchedVin.vin == vin)):
            raise HTTPException(status_code=409, detail=f"{vin} is already on the watchlist.")
        row = WatchedVin(vin=vin, note=(body.note or "").strip() or None)
        session.add(row)
        try:
            session.commit()
        except IntegrityError as exc:  # race with a parallel request
            session.rollback()
            raise HTTPException(status_code=409, detail=f"{vin} is already watched.") from exc
        return row.to_dict()

    @api.delete("/watchlist/{vin}", status_code=204)
    async def remove_watch(vin: str, session: Session = Depends(get_session)) -> None:
        row = session.scalar(select(WatchedVin).where(WatchedVin.vin == clean_vin(vin)))
        if row is None:
            raise HTTPException(status_code=404, detail="VIN is not on the watchlist.")
        session.delete(row)
        session.commit()

    @api.post("/watchlist/check")
    async def check_now(request: Request) -> dict[str, Any]:
        return {"new_lots_per_vin": await _run_watch_job(request.app)}

    app.include_router(api)
    return app


async def _run_watch_job(app: FastAPI) -> dict[str, int]:
    async with app.state.watch_lock:
        return await check_watchlist(
            app.state.settings, app.state.providers, app.state.session_factory, app.state.http
        )


app = create_app()
