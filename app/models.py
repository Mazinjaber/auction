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
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def key(self) -> str:
        return f"{self.source}:{self.lot_id}"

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
