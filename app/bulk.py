"""Bulk VIN search: many VINs in one background job, results as a table / CSV."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
from typing import Any

from fastapi import FastAPI
from sqlalchemy import update

from app.aggregator import search_all
from app.cache import get_cached, set_cached
from app.db import BulkJob, User, record_sightings, utcnow
from app.history import record_history
from app.models import Lot
from app.plans import log_search
from app.vin import validate_vin

log = logging.getLogger(__name__)
_SPLIT = re.compile(r"[\s,;]+")
CSV_COLUMNS = [
    "vin", "status", "exact_matches", "possible_matches", "web_mentions", "source", "lot_id",
    "year", "make",
    "model", "location", "sale_date", "current_bid", "url", "failed_sources",
]  # fmt: skip


def parse_vins(raw: str | list[str]) -> tuple[list[str], list[str]]:
    """Split pasted text into (unique valid VINs in order, invalid entries)."""
    items = raw if isinstance(raw, list) else _SPLIT.split(raw or "")
    valid: list[str] = []
    invalid: list[str] = []
    for item in items:
        if not str(item).strip():
            continue
        ok, vin, _ = validate_vin(str(item))
        if ok and vin not in valid:
            valid.append(vin)
        elif not ok:
            invalid.append(str(item).strip()[:40])
    return valid, invalid


def _row(vin: str, lots: list[dict[str, Any]], sources: list[dict[str, Any]]) -> dict[str, Any]:
    exact = [x for x in lots if x.get("vin_match") in (None, "exact")]
    web = [x for x in lots if x.get("vin_match") == "web"]
    possible = [x for x in lots if x.get("vin_match") == "partial"]
    best = (exact or possible or web or [None])[0]
    status = "found" if exact else "possible" if possible else "web only" if web else "not found"
    return {
        "vin": vin,
        "status": status,
        "exact_matches": len(exact),
        "possible_matches": len(possible),
        "web_mentions": len(web),
        "best": best,
        "failed_sources": [s["source"] for s in sources if not s.get("ok")],
    }


async def _search_one(app: FastAPI, user: User, vin: str) -> dict[str, Any]:
    cfg = app.state.settings
    with app.state.session_factory() as session:
        cached = get_cached(session, vin, cfg.cache_minutes)
    if cached:
        with app.state.session_factory() as session:
            lots = [Lot.from_dict(x) for x in cached.get("lots", [])]
            record_sightings(session, user.id, vin, lots)
            record_history(session, vin, lots)
        return _row(vin, cached.get("lots", []), cached.get("sources", []))
    res = await search_all(
        app.state.providers, vin, cfg.search_timeout_s, states=cfg.allowed_state_set
    )
    lots = [lot.to_dict() for lot in res.lots]
    sources = [s.to_dict() for s in res.sources]
    with app.state.session_factory() as session:
        log_search(session, user, vin)
        record_sightings(session, user.id, vin, res.lots)
        record_history(session, vin, res.lots)
        if app.state.providers and all(s.ok for s in res.sources):
            payload = {"vin": vin, "found": len(lots), "lots": lots, "sources": sources}
            set_cached(session, vin, {**payload, "vehicle": {}, "vin_warning": None})
    return _row(vin, lots, sources)


async def run_bulk_job(app: FastAPI, job_id: int) -> None:
    factory = app.state.session_factory
    with factory() as session:
        job = session.get(BulkJob, job_id)
        user = session.get(User, job.user_id)
        vins = list((job.vins or {}).get("vins", []))
        job.status = "running"
        session.commit()
    rows: dict[str, dict[str, Any]] = {}
    sem = asyncio.Semaphore(max(1, app.state.settings.bulk_concurrency))

    async def one(vin: str) -> None:
        async with sem:
            try:
                rows[vin] = await _search_one(app, user, vin)
            except Exception as exc:  # noqa: BLE001 - one VIN must not sink the job
                log.exception("bulk search failed for %s", vin)
                rows[vin] = {"vin": vin, "status": f"error: {type(exc).__name__}",
                             "exact_matches": 0, "possible_matches": 0, "best": None,
                             "failed_sources": []}  # fmt: skip
            with factory() as session:  # progress for the UI
                session.execute(update(BulkJob).where(BulkJob.id == job_id).values(done=len(rows)))
                session.commit()

    try:
        await asyncio.gather(*(one(v) for v in vins))
        status, error = "done", None
    except Exception as exc:  # noqa: BLE001
        log.exception("bulk job %s failed", job_id)
        status, error = "failed", type(exc).__name__
    with factory() as session:
        job = session.get(BulkJob, job_id)
        job.results = {"rows": [rows[v] for v in vins if v in rows]}
        job.done, job.status, job.error, job.finished_at = len(rows), status, error, utcnow()
        session.commit()


def rows_to_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for r in rows:
        best = r.get("best") or {}
        writer.writerow(
            {
                "vin": r["vin"],
                "status": r["status"],
                "exact_matches": r["exact_matches"],
                "possible_matches": r["possible_matches"],
                "web_mentions": r.get("web_mentions", 0),
                "source": best.get("source"),
                "lot_id": best.get("lot_id"),
                "year": best.get("year"),
                "make": best.get("make"),
                "model": best.get("model"),
                "location": best.get("location"),
                "sale_date": best.get("sale_date"),
                "current_bid": best.get("current_bid"),
                "url": best.get("url"),
                "failed_sources": " ".join(r.get("failed_sources") or []),
            }
        )
    return buf.getvalue()
