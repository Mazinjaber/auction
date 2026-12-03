"""Plain data objects shared across the app."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Lot:
    source: str
    lot_id: str
    vin: str | None = None
    year: int | None = None
    make: str | None = None
    model: str | None = None
    damage: str | None = None
    title_type: str | None = None
    odometer: int | None = None
    current_bid: float | None = None
    buy_now: float | None = None
    sale_date: str | None = None  # ISO 8601 when parseable, raw string otherwise
    location: str | None = None
    url: str | None = None
    image_url: str | None = None
    vin_match: str | None = None  # "exact" or "partial" (auction masked part of the VIN)
    photos: list[str] = field(default_factory=list)  # all photo URLs; image_url is the first
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if self.image_url and self.image_url not in self.photos:
            self.photos = [self.image_url, *self.photos]
        if not self.image_url and self.photos:
            self.image_url = self.photos[0]

    @property
    def key(self) -> str:
        return f"{self.source}:{self.lot_id}"

    def fill_missing(self, other: Lot) -> None:
        """Copy fields this lot lacks (photo, bid, location...) from another copy of it."""
        for name in self.__dataclass_fields__:
            if name in ("source", "lot_id", "raw", "vin_match", "photos"):
                continue
            if getattr(self, name) in (None, "") and getattr(other, name) not in (None, ""):
                setattr(self, name, getattr(other, name))
        if not self.photos and other.photos:
            self.photos = list(other.photos)
        if not self.image_url and self.photos:
            self.image_url = self.photos[0]

    def to_dict(self, include_raw: bool = False) -> dict[str, Any]:
        d = asdict(self)
        if not include_raw:
            d.pop("raw", None)
        d["key"] = self.key
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Lot:
        names = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass
class SourceStatus:
    source: str
    ok: bool
    count: int = 0
    seconds: float = 0.0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SearchResult:
    vin: str
    lots: list[Lot]
    sources: list[SourceStatus]
