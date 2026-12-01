"""Database models, engine/session helpers and sighting bookkeeping."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, DateTime, Engine, String, Text, UniqueConstraint, create_engine, select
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


class WatchedVin(Base):
    __tablename__ = "watched_vins"

    id: Mapped[int] = mapped_column(primary_key=True)
    vin: Mapped[str] = mapped_column(String(17), unique=True, index=True)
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
    __tablename__ = "lot_sightings"
    __table_args__ = (UniqueConstraint("source", "lot_id", name="uq_sighting_source_lot"),)

    id: Mapped[int] = mapped_column(primary_key=True)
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
        return create_engine(url, connect_args={"check_same_thread": False})
    if url.startswith("postgres://"):  # Heroku/DO style -> SQLAlchemy psycopg3 driver
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return create_engine(url, pool_pre_ping=True)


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


def record_sightings(session: Session, vin: str, lots: list[Lot]) -> list[Lot]:
    """Upsert sightings. Existing rows get fresh data/last_seen; returns only new lots."""
    if not lots:
        return []
    now = utcnow()
    keys = {(lot.source, lot.lot_id) for lot in lots}
    existing = {
        (row.source, row.lot_id): row
        for row in session.scalars(
            select(LotSighting)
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
                vin=vin, source=lot.source, lot_id=lot.lot_id, data=data,
                first_seen=now, last_seen=now,
            )  # fmt: skip
            session.add(row)
            existing[(lot.source, lot.lot_id)] = row
            new.append(lot)
    session.commit()
    return new


def history_for(session: Session, vin: str) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(LotSighting).where(LotSighting.vin == vin).order_by(LotSighting.last_seen.desc())
    )
    return [row.to_dict() for row in rows]
