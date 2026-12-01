"""Saved searches: year range + make + model + max bid, with alerts on new matches."""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.aggregator import search_keywords_all
from app.alerts import send_alert
from app.config import Settings
from app.db import SavedSearch, SavedSearchHit, User, utcnow
from app.models import Lot
from app.providers.base import Provider

log = logging.getLogger(__name__)


def build_query(ss: SavedSearch) -> str:
    """Keyword text sent to the auction search, e.g. "2018 honda accord"."""
    parts: list[str] = []
    if ss.year_min and ss.year_min == ss.year_max:
        parts.append(str(ss.year_min))
    parts.append(ss.make)
    if ss.model:
        parts.append(ss.model)
    return " ".join(parts).strip().lower()


def lot_matches(ss: SavedSearch, lot: Lot) -> bool:
    """Keyword search is fuzzy, so filter strictly on our side."""
    if ss.year_min or ss.year_max:
        if lot.year is None:
            return False
        if ss.year_min and lot.year < ss.year_min:
            return False
        if ss.year_max and lot.year > ss.year_max:
            return False
    if (lot.make or "").strip().lower() != ss.make.strip().lower():
        return False
    if ss.model and ss.model.strip().lower() not in (lot.model or "").lower():
        return False
    return not (ss.max_bid is not None and (lot.current_bid or 0) > ss.max_bid)


def record_hits(session: Session, ss: SavedSearch, lots: list[Lot]) -> list[Lot]:
    """Store matches for a saved search; return only the ones never seen before."""
    seen = {
        (h.source, h.lot_id)
        for h in session.scalars(
            select(SavedSearchHit).where(SavedSearchHit.saved_search_id == ss.id)
        )
    }
    new: list[Lot] = []
    for lot in lots:
        if (lot.source, lot.lot_id) in seen:
            continue
        seen.add((lot.source, lot.lot_id))
        session.add(
            SavedSearchHit(
                saved_search_id=ss.id, source=lot.source, lot_id=lot.lot_id, data=lot.to_dict()
            )
        )
        new.append(lot)
    return new


async def run_saved_searches(
    settings: Settings,
    providers: list[Provider],
    session_factory: sessionmaker[Session],
    client: httpx.AsyncClient | None = None,
    only_id: int | None = None,
) -> dict[int, dict[str, Any]]:
    """Run saved searches. Identical queries share one scraper run.

    The first run of a saved search records a baseline without alerting
    (the user sees those matches in the UI); later runs alert on new lots.
    """
    with session_factory() as session:
        q = select(SavedSearch)
        if only_id is not None:
            q = q.where(SavedSearch.id == only_id)
        searches = list(session.scalars(q))
    by_query: dict[str, list[int]] = defaultdict(list)
    for ss in searches:
        by_query[build_query(ss)].append(ss.id)

    out: dict[int, dict[str, Any]] = {}
    for query, ids in by_query.items():
        try:
            res = await search_keywords_all(providers, query, settings.search_timeout_s)
        except Exception:
            log.exception("saved search query failed: %s", query)
            continue
        for ss_id in ids:
            with session_factory() as session:
                ss = session.get(SavedSearch, ss_id)
                if ss is None:
                    continue
                matches = [lot for lot in res.lots if lot_matches(ss, lot)]
                first_run = ss.last_checked_at is None
                new = record_hits(session, ss, matches)
                ss.last_checked_at = utcnow()
                user = session.get(User, ss.user_id)
                session.commit()
                if new and not first_run and user:
                    await send_alert(
                        settings,
                        f"saved search '{query}'",
                        new,
                        client,
                        email_to=user.email,
                        webhook_url=user.alert_webhook_url,
                        use_global_channels=user.is_admin,
                    )
                out[ss_id] = {
                    "query": query,
                    "matches": [lot.to_dict() for lot in matches],
                    "new": len(new),
                    "baseline": first_run,
                    "sources": [s.to_dict() for s in res.sources],
                }
    return out
