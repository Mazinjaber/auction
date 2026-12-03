"""Database models, engine/session helpers and sighting bookkeeping."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Engine,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.models import Lot

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite drops tzinfo; treat naive values from the DB as UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def iso(dt: datetime | None) -> str | None:
    dt = as_utc(dt)
    return dt.isoformat() if dt else None


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, datetime: DateTime(timezone=True)}


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    plan: Mapped[str] = mapped_column(String(20), default="free")  # free | pro
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    alert_webhook_url: Mapped[str | None] = mapped_column(Text, default=None)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(100), index=True, default=None)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(100), default=None)
    subscription_status: Mapped[str | None] = mapped_column(String(40), default=None)
    # Extra alert channels
    telegram_chat_id: Mapped[str | None] = mapped_column(String(40), default=None)
    telegram_link_code: Mapped[str | None] = mapped_column(String(40), index=True, default=None)
    phone: Mapped[str | None] = mapped_column(String(20), default=None)  # E.164, for SMS
    ntfy_topic: Mapped[str | None] = mapped_column(String(80), default=None)  # phone push
    sale_reminders: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "plan": self.plan,
            "is_admin": self.is_admin,
            "alert_webhook_url": self.alert_webhook_url,
            "subscription_status": self.subscription_status,
            "has_billing": bool(self.stripe_customer_id),
            "telegram_connected": bool(self.telegram_chat_id),
            "phone": self.phone,
            "ntfy_topic": self.ntfy_topic,
            "sale_reminders": self.sale_reminders,
            "created_at": iso(self.created_at),
        }


def _user_fk() -> Mapped[int]:
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class WatchedVin(Base):
    __tablename__ = "watched_vins"
    __table_args__ = (UniqueConstraint("user_id", "vin", name="uq_watch_user_vin"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = _user_fk()
    vin: Mapped[str] = mapped_column(String(17), index=True)
    note: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_checked_at: Mapped[datetime | None] = mapped_column(default=None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "vin": self.vin,
            "note": self.note,
            "created_at": iso(self.created_at),
            "last_checked_at": iso(self.last_checked_at),
        }


class LotSighting(Base):
    """Every lot a user has ever seen for a VIN (their personal history)."""

    __tablename__ = "lot_sightings"
    __table_args__ = (
        UniqueConstraint("user_id", "source", "lot_id", name="uq_sighting_user_source_lot"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = _user_fk()
    vin: Mapped[str] = mapped_column(String(17), index=True)
    source: Mapped[str] = mapped_column(String(50))
    lot_id: Mapped[str] = mapped_column(String(100))
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
    first_seen: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(default=utcnow)

    def to_dict(self) -> dict[str, Any]:
        return {
            **(self.data or {}),
            "source": self.source,
            "lot_id": self.lot_id,
            "key": f"{self.source}:{self.lot_id}",
            "first_seen": iso(self.first_seen),
            "last_seen": iso(self.last_seen),
        }


class SearchLog(Base):
    """One row per paid (non-cached) search; used for daily plan limits."""

    __tablename__ = "search_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = _user_fk()
    vin: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class SavedSearch(Base):
    __tablename__ = "saved_searches"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = _user_fk()
    make: Mapped[str] = mapped_column(String(60))
    model: Mapped[str | None] = mapped_column(String(60), default=None)
    year_min: Mapped[int | None] = mapped_column(Integer, default=None)
    year_max: Mapped[int | None] = mapped_column(Integer, default=None)
    max_bid: Mapped[float | None] = mapped_column(Float, default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_checked_at: Mapped[datetime | None] = mapped_column(default=None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "make": self.make,
            "model": self.model,
            "year_min": self.year_min,
            "year_max": self.year_max,
            "max_bid": self.max_bid,
            "created_at": iso(self.created_at),
            "last_checked_at": iso(self.last_checked_at),
        }


class SavedSearchHit(Base):
    """Lots already matched by a saved search (so we only alert on new ones)."""

    __tablename__ = "saved_search_hits"
    __table_args__ = (
        UniqueConstraint("saved_search_id", "source", "lot_id", name="uq_hit_search_source_lot"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    saved_search_id: Mapped[int] = mapped_column(
        ForeignKey("saved_searches.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[str] = mapped_column(String(50))
    lot_id: Mapped[str] = mapped_column(String(100))
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
    first_seen: Mapped[datetime] = mapped_column(default=utcnow)


class VehicleHistory(Base):
    """Every listing ever seen for a VIN, across all users (public auction data).

    Powers the VIN history & price report. Per-user `lot_sightings` stay separate
    because they decide what is "new" for each user's alerts.
    """

    __tablename__ = "vehicle_history"
    __table_args__ = (UniqueConstraint("source", "lot_id", name="uq_history_source_lot"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    vin: Mapped[str] = mapped_column(String(17), index=True)
    source: Mapped[str] = mapped_column(String(50))
    lot_id: Mapped[str] = mapped_column(String(100))
    vin_match: Mapped[str | None] = mapped_column(String(10), default=None)
    sale_date: Mapped[str | None] = mapped_column(String(40), default=None)
    last_bid: Mapped[float | None] = mapped_column(Float, default=None)
    max_bid: Mapped[float | None] = mapped_column(Float, default=None)
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
    first_seen: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(default=utcnow)


class IndexedListing(Base):
    """Listings we crawl ourselves from sites whose own search can't find a VIN
    (e.g. Public Surplus). VIN lookups then hit this table instantly."""

    __tablename__ = "indexed_listings"
    __table_args__ = (UniqueConstraint("source", "lot_id", name="uq_index_source_lot"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(50), index=True)
    lot_id: Mapped[str] = mapped_column(String(100))
    vin: Mapped[str] = mapped_column(String(17), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
    first_seen: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(default=utcnow)


class PushSubscription(Base):
    """A browser/device that receives built-in (Web Push) notifications for a user."""

    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = _user_fk()
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    label: Mapped[str | None] = mapped_column(String(120), default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_ok_at: Mapped[datetime | None] = mapped_column(default=None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "created_at": iso(self.created_at),
            "last_ok_at": iso(self.last_ok_at),
        }


class AppKV(Base):
    """Small app-wide values the app creates for itself (e.g. its Web Push keys)."""

    __tablename__ = "app_kv"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class BulkJob(Base):
    """A bulk VIN search running in the background."""

    __tablename__ = "bulk_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = _user_fk()
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|running|done|failed
    total: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)
    vins: Mapped[dict[str, Any]] = mapped_column(default=dict)  # {"vins": [...]}
    results: Mapped[dict[str, Any]] = mapped_column(default=dict)  # {"rows": [...]}
    error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(default=None)

    def to_dict(self, include_rows: bool = True) -> dict[str, Any]:
        out = {
            "id": self.id,
            "status": self.status,
            "total": self.total,
            "done": self.done,
            "error": self.error,
            "created_at": iso(self.created_at),
            "finished_at": iso(self.finished_at),
        }
        if include_rows:
            out["rows"] = (self.results or {}).get("rows", [])
        return out


class SaleReminder(Base):
    """A 'sale soon' reminder already sent (so each lot is reminded once per user)."""

    __tablename__ = "sale_reminders"
    __table_args__ = (
        UniqueConstraint("user_id", "source", "lot_id", name="uq_reminder_user_source_lot"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = _user_fk()
    source: Mapped[str] = mapped_column(String(50))
    lot_id: Mapped[str] = mapped_column(String(100))
    sent_at: Mapped[datetime] = mapped_column(default=utcnow)


class SearchCache(Base):
    """Recent search results per VIN, so repeat searches don't pay for scraper runs."""

    __tablename__ = "search_cache"

    vin: Mapped[str] = mapped_column(String(17), primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


# --- engine / sessions -------------------------------------------------------


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        path = url.split("///", 1)[-1]
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False})
        event.listen(engine, "connect", _sqlite_pragmas)
        return engine
    if url.startswith("postgres://"):  # Heroku/DO style -> SQLAlchemy psycopg3 driver
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return create_engine(url, pool_pre_ping=True)


def _sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")  # enforce ON DELETE CASCADE
    cur.close()


def make_sessionmaker(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    with factory() as session:
        yield session


def run_migrations(url: str) -> None:
    """Equivalent to `alembic upgrade head`, run in-process."""
    from alembic.config import Config

    from alembic import command

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")


# --- sightings ---------------------------------------------------------------


def record_sightings(session: Session, user_id: int, vin: str, lots: list[Lot]) -> list[Lot]:
    """Upsert a user's sightings. Existing rows get fresh data/last_seen; returns new lots."""
    if not lots:
        return []
    now = utcnow()
    keys = {(lot.source, lot.lot_id) for lot in lots}
    existing = {
        (row.source, row.lot_id): row
        for row in session.scalars(
            select(LotSighting)
            .where(LotSighting.user_id == user_id)
            .where(LotSighting.source.in_({s for s, _ in keys}))
            .where(LotSighting.lot_id.in_({lid for _, lid in keys}))
        )
    }
    new: list[Lot] = []
    for lot in lots:
        data = lot.to_dict()
        row = existing.get((lot.source, lot.lot_id))
        if row:
            row.data = data
            row.last_seen = now
        else:
            row = LotSighting(
                user_id=user_id, vin=vin, source=lot.source, lot_id=lot.lot_id, data=data,
                first_seen=now, last_seen=now,
            )  # fmt: skip
            session.add(row)
            existing[(lot.source, lot.lot_id)] = row
            new.append(lot)
    session.commit()
    return new


# A listing counts as "active" on the watchlist when it was seen recently (the full watch
# check runs every few hours) and its sale date isn't in the past.
ACTIVE_WITHIN = timedelta(days=4)


def watch_summaries(session: Session, user_id: int, vins: list[str]) -> dict[str, dict[str, Any]]:
    """Per watched VIN: car name, photo, where it's listed now, next sale, top bid.

    Built only from this user's own sightings (never another user's data)."""
    from app.normalize import to_datetime

    out: dict[str, dict[str, Any]] = {}
    if not vins:
        return out
    rows = session.scalars(
        select(LotSighting)
        .where(LotSighting.user_id == user_id, LotSighting.vin.in_(vins))
        .order_by(LotSighting.last_seen.desc())
    )
    now = utcnow()
    by_vin: dict[str, list[LotSighting]] = {}
    for row in rows:
        by_vin.setdefault(row.vin, []).append(row)
    for vin, sightings in by_vin.items():
        exact = [r for r in sightings if (r.data or {}).get("vin_match") in (None, "exact")]
        named = next((r.data for r in exact + sightings if (r.data or {}).get("make")), {})
        photos = [
            (r.data or {}).get("image_url") or next(iter((r.data or {}).get("photos") or []), None)
            for r in exact + sightings
        ]
        photo = next((p for p in photos if p), None)
        active = []
        for r in exact:
            sale = to_datetime((r.data or {}).get("sale_date"))
            if (now - as_utc(r.last_seen)) <= ACTIVE_WITHIN and (sale is None or sale > now):
                active.append((r, sale))
        upcoming = sorted(s for _, s in active if s)
        bids = [float(b) for r, _ in active if (b := (r.data or {}).get("current_bid"))]
        out[vin] = {
            "title": " ".join(str(named[k]) for k in ("year", "make", "model") if named.get(k))
            or None,
            "photo": photo,
            "active": len(active),
            "auctions": sorted({r.source for r, _ in active}),
            "locations": sorted(
                {str(r.data["location"]) for r, _ in active if (r.data or {}).get("location")}
            )[:3],
            "next_sale": upcoming[0].isoformat() if upcoming else None,
            "top_bid": max(bids) if bids else None,
            "times_seen": len(sightings),
            "last_seen": iso(sightings[0].last_seen),
        }
    return out


def history_for(session: Session, user_id: int, vin: str) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(LotSighting)
        .where(LotSighting.user_id == user_id, LotSighting.vin == vin)
        .order_by(LotSighting.last_seen.desc())
    )
    return [row.to_dict() for row in rows]
