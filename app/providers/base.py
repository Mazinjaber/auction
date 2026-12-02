"""The Provider interface. Every auction source implements this."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.models import Lot


class ProviderError(Exception):
    """A provider failed in an expected way. Message is safe to show users (no secrets)."""


class Provider(ABC):
    name: str
    supports_keywords: bool = True  # False = skipped by saved-search (keyword) runs
    max_seconds: float | None = None  # this source's own time limit (None = search default)
    # True = costs nothing when there's no new listing, so it can run in the frequent
    # "fast check" of watched VINs (measured: bid.cars, Public Surplus index, Manheim).
    fast_ok: bool = False

    @abstractmethod
    async def search(self, vin: str) -> list[Lot]:
        """Return every lot this source has for `vin` (may include masked VINs)."""

    async def search_keywords(self, query: str) -> list[Lot]:
        """Free-text search (e.g. "2018 honda accord"). Optional; default: unsupported."""
        raise ProviderError(f"{self.name}: keyword search not supported")

    async def aclose(self) -> None:  # noqa: B027 - optional hook, default is a no-op
        """Release network resources."""
