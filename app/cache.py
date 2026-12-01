"""Search result cache stored in the `search_cache` table (shared across workers)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.db import SearchCache, as_utc, utcnow


def get_cached(session: Session, vin: str, max_age_minutes: int) -> dict[str, Any] | None:
    if max_age_minutes <= 0:
        return None
    row = session.get(SearchCache, vin)
    if row is None:
        return None
    if utcnow() - as_utc(row.created_at) > timedelta(minutes=max_age_minutes):
        return None
    return {**row.payload, "cached_at": as_utc(row.created_at).isoformat()}


def set_cached(session: Session, vin: str, payload: dict[str, Any]) -> None:
    row = session.get(SearchCache, vin)
    if row is None:
        session.add(SearchCache(vin=vin, payload=payload, created_at=utcnow()))
    else:
        row.payload = payload
        row.created_at = utcnow()
    session.commit()
