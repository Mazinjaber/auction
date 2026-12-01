"""Background job: re-search every watched VIN and alert on new lots."""

from __future__ import annotations

import logging
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.aggregator import search_all
from app.alerts import send_alert
from app.config import Settings
from app.db import WatchedVin, record_sightings, utcnow
from app.providers.base import Provider

log = logging.getLogger(__name__)


async def check_watchlist(
    settings: Settings,
    providers: list[Provider],
    session_factory: sessionmaker[Session],
    client: httpx.AsyncClient | None = None,
) -> dict[str, int]:
    """Check each watched VIN one at a time (keeps scraper load predictable)."""
    with session_factory() as session:
        vins = list(session.scalars(select(WatchedVin.vin).order_by(WatchedVin.id)))
    results: dict[str, int] = {}
    for vin in vins:
        try:
            res = await search_all(providers, vin, settings.search_timeout_s)
            with session_factory() as session:
                new_lots = record_sightings(session, vin, res.lots)
                watched = session.scalar(select(WatchedVin).where(WatchedVin.vin == vin))
                if watched:
                    watched.last_checked_at = utcnow()
                    session.commit()
            if new_lots:
                await send_alert(settings, vin, new_lots, client)
            results[vin] = len(new_lots)
        except Exception:  # one bad VIN must not stop the rest
            log.exception("watch check failed for %s", vin)
            results[vin] = 0
    log.info("watchlist check done: %s", results)
    return results


def job_kwargs() -> dict[str, Any]:
    return {"max_instances": 1, "coalesce": True, "id": "watchlist", "replace_existing": True}
