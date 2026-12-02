"""Background job: re-search every watched VIN and alert each watcher about new lots."""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.aggregator import search_all
from app.config import Settings
from app.db import User, WatchedVin, record_sightings, utcnow
from app.history import record_history
from app.notify import notify_user
from app.providers.base import Provider

log = logging.getLogger(__name__)


async def check_watchlist(
    settings: Settings,
    providers: list[Provider],
    session_factory: sessionmaker[Session],
    client: httpx.AsyncClient | None = None,
    user_id: int | None = None,
) -> dict[str, int]:
    """Check watched VINs one at a time. A VIN watched by several users is searched once.

    Returns {vin: number of new lots} (for one user when `user_id` is given;
    otherwise the most any single watcher got).
    """
    with session_factory() as session:
        q = select(WatchedVin.vin, WatchedVin.user_id).order_by(WatchedVin.id)
        if user_id is not None:
            q = q.where(WatchedVin.user_id == user_id)
        watchers: dict[str, list[int]] = defaultdict(list)
        for vin, uid in session.execute(q):
            watchers[vin].append(uid)

    results: dict[str, int] = {}
    for vin, user_ids in watchers.items():
        results[vin] = 0
        try:
            res = await search_all(
                providers, vin, settings.search_timeout_s, states=settings.allowed_state_set
            )
        except Exception:  # one bad VIN must not stop the rest
            log.exception("watch search failed for %s", vin)
            continue
        with session_factory() as session:
            record_history(session, vin, res.lots)
        for uid in user_ids:
            try:
                with session_factory() as session:
                    new_lots = record_sightings(session, uid, vin, res.lots)
                    watched = session.scalar(
                        select(WatchedVin).where(WatchedVin.vin == vin, WatchedVin.user_id == uid)
                    )
                    if watched:
                        watched.last_checked_at = utcnow()
                    user = session.get(User, uid)
                    session.commit()
                # Alert only on confirmed VINs. A "partial" match only shares the first 11
                # characters (often a different car), so we just mention how many there are.
                exact = [lot for lot in new_lots if lot.vin_match == "exact"]
                possible = sum(1 for lot in new_lots if lot.vin_match == "partial")
                web = sum(1 for lot in new_lots if lot.vin_match == "web")
                extras = []
                if possible:
                    extras.append(f"{possible} new possible match(es) with the same first 11 VIN "
                                  "characters (could be other cars)")  # fmt: skip
                if web:
                    extras.append(f"{web} new web page(s) mentioning this VIN")
                note = ("Also " + " and ".join(extras) + ". Open the app to check them."
                        if extras else None)  # fmt: skip
                if exact and user:
                    await notify_user(
                        settings, user, vin, exact, client, note=note,
                        session_factory=session_factory,
                    )  # fmt: skip
                results[vin] = max(results[vin], len(exact))  # real listings only
            except Exception:
                log.exception("watch update failed for %s / user %s", vin, uid)
    log.info("watchlist check done: %s", results)
    return results


def job_kwargs(job_id: str = "watchlist") -> dict[str, Any]:
    return {"max_instances": 1, "coalesce": True, "id": job_id, "replace_existing": True}
