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


def fill_template(value: Any, variables: dict[str, str]) -> Any:
    """Recursively replace every "{name}" (e.g. "{vin}", "{query}") inside strings."""
    if isinstance(value, str):
        for name, replacement in variables.items():
            value = value.replace("{" + name + "}", replacement)
        return value
    if isinstance(value, list):
        return [fill_template(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: fill_template(v, variables) for k, v in value.items()}
    return value


def _load(template: str | dict[str, Any] | None) -> dict[str, Any] | None:
    return json.loads(template) if isinstance(template, str) else template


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
        keyword_template: str | dict[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.actor_id = actor_id
        self.input_template = _load(input_template)
        self.keyword_template = _load(keyword_template)
        self.token = token
        self.timeout_s = timeout_s
        # Apify stops the actor run at `timeout_s`; allow a little extra for the response.
        self.max_seconds = timeout_s + 10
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
        # {vin11} = the first 11 characters: exactly what Copart/IAAI show publicly, so a
        # prefix search catches a listed car even when the auction hides the serial number.
        return await self._run(fill_template(self.input_template, {"vin": vin, "vin11": vin[:11]}))

    @property
    def supports_keywords(self) -> bool:  # type: ignore[override]
        return bool(self.keyword_template)

    async def search_keywords(self, query: str) -> list[Lot]:
        if not self.keyword_template:
            return await super().search_keywords(query)
        return await self._run(fill_template(self.keyword_template, {"query": query}))

    async def _run(self, payload: dict[str, Any]) -> list[Lot]:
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
