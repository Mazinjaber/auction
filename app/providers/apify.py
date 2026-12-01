"""Generic provider that runs an Apify actor synchronously and normalizes its dataset."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app.models import Lot
from app.normalize import normalize_record
from app.providers.base import Provider, ProviderError

log = logging.getLogger(__name__)

APIFY_BASE = "https://api.apify.com/v2"


def fill_template(value: Any, vin: str) -> Any:
    """Recursively replace every "{vin}" inside strings of a JSON-like structure."""
    if isinstance(value, str):
        return value.replace("{vin}", vin)
    if isinstance(value, list):
        return [fill_template(v, vin) for v in value]
    if isinstance(value, dict):
        return {k: fill_template(v, vin) for k, v in value.items()}
    return value


class ApifyProvider(Provider):
    def __init__(
        self,
        name: str,
        actor_id: str,
        input_template: str | dict[str, Any],
        token: str,
        timeout_s: float = 120.0,
        source_field: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.name = name
        self.actor_id = actor_id
        self.input_template = (
            json.loads(input_template) if isinstance(input_template, str) else input_template
        )
        self.token = token
        self.timeout_s = timeout_s
        self.source_field = source_field or None
        self._client = client
        self._owns_client = client is None

    @property
    def endpoint(self) -> str:
        actor = self.actor_id.replace("/", "~")
        return f"{APIFY_BASE}/acts/{actor}/run-sync-get-dataset-items"

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            # A little longer than the actor timeout so Apify can answer first.
            self._client = httpx.AsyncClient(timeout=self.timeout_s + 15)
        return self._client

    async def search(self, vin: str) -> list[Lot]:
        payload = fill_template(self.input_template, vin)
        params = {"timeout": int(self.timeout_s)}
        # Token goes in a header, not the URL, so it never shows up in request logs.
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            resp = await self._get_client().post(
                self.endpoint, params=params, json=payload, headers=headers
            )
        except httpx.TimeoutException as exc:
            raise ProviderError(f"{self.name}: Apify request timed out") from exc
        except httpx.HTTPError as exc:
            # Keep the URL and request details out of user-facing errors.
            raise ProviderError(f"{self.name}: network error ({type(exc).__name__})") from exc

        if resp.status_code >= 400:
            raise ProviderError(f"{self.name}: Apify HTTP {resp.status_code} {_apify_error(resp)}")
        try:
            items = resp.json()
        except ValueError as exc:
            raise ProviderError(f"{self.name}: Apify returned non-JSON") from exc
        if not isinstance(items, list):
            raise ProviderError(f"{self.name}: unexpected Apify response shape")

        lots: list[Lot] = []
        for item in items:
            source = self.name
            if self.source_field and isinstance(item, dict) and item.get(self.source_field):
                source = str(item[self.source_field]).strip().lower()
            lot = normalize_record(source, item)
            if lot:
                lots.append(lot)
        log.info("%s returned %d items, %d normalized", self.name, len(items), len(lots))
        return lots

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None


def _apify_error(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error", {})
        return str(err.get("message") or err.get("type") or "")[:200]
    except (ValueError, AttributeError):
        return ""
