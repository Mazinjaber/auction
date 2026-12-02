"""'Sale soon' reminders: alert watchers when a confirmed lot sells within N hours."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import LotSighting, SaleReminder, User, WatchedVin, utcnow
from app.models import Lot
from app.normalize import to_datetime
from app.notify import notify_user

log = logging.getLogger(__name__)


async def send_sale_reminders(
    settings: Settings,
    session_factory: sessionmaker[Session],
    client: httpx.AsyncClient | None = None,
) -> dict[int, int]:
    """Returns {user_id: lots reminded}. Each lot is reminded once per user."""
    now = utcnow()
    horizon = now + timedelta(hours=settings.reminder_hours)
    due: dict[int, list[Lot]] = defaultdict(list)
    with session_factory() as session:
        rows = session.execute(
            select(LotSighting, User)
            .join(User, User.id == LotSighting.user_id)
            .join(
                WatchedVin,
                (WatchedVin.user_id == LotSighting.user_id) & (WatchedVin.vin == LotSighting.vin),
            )
            .where(User.sale_reminders.is_(True))
        ).all()
        sent = {(r.user_id, r.source, r.lot_id) for r in session.scalars(select(SaleReminder))}
        users = {}
        for sighting, user in rows:
            data = sighting.data or {}
            if data.get("vin_match") not in (None, "exact"):
                continue  # only confirmed auction lots get reminders
            when = to_datetime(data.get("sale_date"))
            if when is None or not (now < when <= horizon):
                continue
            if (user.id, sighting.source, sighting.lot_id) in sent:
                continue
            due[user.id].append(Lot.from_dict(data))
            users[user.id] = user
    out: dict[int, int] = {}
    for user_id, lots in due.items():
        user = users[user_id]
        hours = settings.reminder_hours
        results = await notify_user(
            settings,
            user,
            f"sale within {hours}h",
            lots,
            client,
            title=f"⏰ Watched car sells within {hours} hours",
            session_factory=session_factory,
        )
        if not any(results.values()):
            log.info("no channel delivered the reminder for user %s; will retry", user_id)
            continue
        with session_factory() as session:
            for lot in lots:
                session.add(SaleReminder(user_id=user_id, source=lot.source, lot_id=lot.lot_id))
            try:
                session.commit()
            except IntegrityError:  # another instance just sent it
                session.rollback()
        out[user_id] = len(lots)
    if out:
        log.info("sale reminders sent: %s", out)
    return out
