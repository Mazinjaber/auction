"""VIN history & price report: every listing ever seen for a VIN, across all users.

This is public auction data (no user information is stored here), so one shared
history makes every user's report richer.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import VehicleHistory, iso, utcnow
from app.models import Lot
from app.normalize import to_datetime


def record_history(session: Session, vin: str, lots: list[Lot]) -> None:
    """Upsert every lot into the shared history (keeps the highest bid ever seen)."""
    if not lots:
        return
    now = utcnow()
    existing = {
        (row.source, row.lot_id): row
        for row in session.scalars(
            select(VehicleHistory).where(
                VehicleHistory.source.in_({lot.source for lot in lots}),
                VehicleHistory.lot_id.in_({lot.lot_id for lot in lots}),
            )
        )
    }
    for lot in lots:
        row = existing.get((lot.source, lot.lot_id))
        bid = lot.current_bid
        if row is None:
            row = VehicleHistory(
                vin=vin, source=lot.source, lot_id=lot.lot_id, first_seen=now, max_bid=bid
            )
            session.add(row)
            existing[(lot.source, lot.lot_id)] = row
        # An exact match never gets downgraded back to "partial".
        if row.vin_match != "exact":
            row.vin_match = lot.vin_match
        old = row.data or {}
        old_photos = old.get("photos") or ([old["image_url"]] if old.get("image_url") else [])
        if not lot.photos and old_photos:  # the auction dropped its photos: keep the ones we saw
            lot.photos, lot.image_url = list(old_photos), old_photos[0]
        row.sale_date = lot.sale_date or row.sale_date
        if bid is not None:
            row.last_bid = bid
            row.max_bid = max(bid, row.max_bid or 0)
        row.data = lot.to_dict()
        row.last_seen = now
    session.commit()


def _status(sale_date: str | None) -> str:
    when = to_datetime(sale_date)
    if when is None:
        return "upcoming or unscheduled"
    return "sold or ended" if when < utcnow() else "upcoming"


def build_report(session: Session, vin: str, limit: int | None = None) -> dict[str, Any]:
    """Timeline of appearances (newest first) + price summary for exact matches."""
    rows = list(
        session.scalars(
            select(VehicleHistory)
            .where(VehicleHistory.vin == vin)
            .order_by(VehicleHistory.last_seen.desc())
        )
    )
    exact = [r for r in rows if r.vin_match in (None, "exact")]
    web = [r for r in rows if r.vin_match == "web"]
    entries = [
        {
            "source": r.source,
            "lot_id": r.lot_id,
            "key": f"{r.source}:{r.lot_id}",
            "sale_date": r.sale_date,
            "status": _status(r.sale_date),
            "last_bid": r.last_bid,
            "max_bid": r.max_bid,
            "location": (r.data or {}).get("location"),
            "damage": (r.data or {}).get("damage"),
            "title_type": (r.data or {}).get("title_type"),
            "odometer": (r.data or {}).get("odometer"),
            "url": (r.data or {}).get("url"),
            "first_seen": iso(r.first_seen),
            "last_seen": iso(r.last_seen),
        }
        for r in exact
    ]
    entries.sort(key=lambda e: e["sale_date"] or e["last_seen"] or "", reverse=True)
    bids = [e["max_bid"] for e in entries if e["max_bid"]]
    shown = entries if limit is None or limit < 0 else entries[:limit]
    return {
        "vin": vin,
        "appearances": len(entries),
        "auctions": sorted({e["source"] for e in entries}),
        "price": {
            "lowest_bid": min(bids) if bids else None,
            "highest_bid": max(bids) if bids else None,
            "latest_bid": next((e["last_bid"] for e in entries if e["last_bid"]), None),
        },
        "odometer_readings": sorted({e["odometer"] for e in entries if e["odometer"]}),
        "entries": shown,
        "hidden_entries": len(entries) - len(shown),
        "possible_matches": len(rows) - len(exact) - len(web),
        "web_mentions": [
            {"site": r.source, "url": (r.data or {}).get("url"), "last_seen": iso(r.last_seen)}
            for r in web
        ],
    }
