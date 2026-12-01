"""The Provider interface. Every auction source implements this."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.models import Lot


class ProviderError(Exception):
    """A provider failed in an expected way. Message is safe to show users (no secrets)."""


class Provider(ABC):
    name: str

    @abstractmethod
    async def search(self, vin: str) -> list[Lot]:
        """Return every lot this source has for `vin` (may include masked VINs)."""

    async def aclose(self) -> None:  # noqa: B027 - optional hook, default is a no-op
        """Release network resources."""
