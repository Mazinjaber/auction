"""Plan limits (free / pro) and usage counting."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import SavedSearch, SearchLog, User, WatchedVin, utcnow

PRO_PLANS = {"pro"}


@dataclass
class Limits:
    max_watched: int  # -1 = unlimited, 0 = not allowed
    searches_per_day: int
    max_saved_searches: int


def limits_for(user: User, settings: Settings) -> Limits:
    if user.is_admin:
        return Limits(-1, -1, -1)
    if user.plan in PRO_PLANS:
        return Limits(
            settings.pro_max_watched, settings.pro_searches_per_day, settings.pro_max_saved_searches
        )
    return Limits(
        settings.free_max_watched, settings.free_searches_per_day, settings.free_max_saved_searches
    )


def _start_of_utc_day() -> datetime:
    return utcnow().replace(hour=0, minute=0, second=0, microsecond=0)


def searches_today(session: Session, user_id: int) -> int:
    return session.scalar(
        select(func.count(SearchLog.id)).where(
            SearchLog.user_id == user_id, SearchLog.created_at >= _start_of_utc_day()
        )
    )


def usage(session: Session, user: User, settings: Settings) -> dict[str, Any]:
    lim = limits_for(user, settings)
    return {
        "limits": asdict(lim),
        "searches_today": searches_today(session, user.id),
        "watched": session.scalar(
            select(func.count(WatchedVin.id)).where(WatchedVin.user_id == user.id)
        ),
        "saved_searches": session.scalar(
            select(func.count(SavedSearch.id)).where(SavedSearch.user_id == user.id)
        ),
    }


def ensure_search_quota(session: Session, user: User, settings: Settings, needed: int = 1) -> None:
    """429 when the daily search allowance would be exceeded."""
    limit = limits_for(user, settings).searches_per_day
    if limit >= 0 and searches_today(session, user.id) + needed > limit:
        raise HTTPException(
            status_code=429,
            detail=f"Daily limit reached: {limit} searches per day on the {user.plan} plan. "
            "Upgrade to Pro for unlimited searches, or try again tomorrow (UTC).",
        )


def log_search(session: Session, user: User, vin: str) -> None:
    session.add(SearchLog(user_id=user.id, vin=vin))
    session.commit()


def ensure_can_add(current: int, limit: int, what: str, plan: str) -> None:
    """402 when a plan's item cap is reached (limit -1 = unlimited, 0 = not on this plan)."""
    if limit == 0:
        raise HTTPException(
            status_code=402, detail=f"{what.capitalize()} are a Pro feature. Upgrade to use them."
        )
    if 0 < limit <= current:
        raise HTTPException(
            status_code=402,
            detail=f"Your {plan} plan allows {limit} {what}. Upgrade to Pro for unlimited.",
        )
