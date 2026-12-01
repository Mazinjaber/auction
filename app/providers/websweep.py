"""Web-wide VIN search: a search API finds pages that mention the exact VIN, then
Scrapling opens each page, confirms the VIN is really there and extracts what it can.

Search engines can't be scraped reliably (terms of use, CAPTCHAs), so discovery goes
through an official search API: Firecrawl (default) or Brave Search.

Results are "web mentions" (vin_match="web"): history sites, dealer ads, forums, mirrors.
They may be old or not for sale, so the UI shows them apart and alerts ignore them.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
from collections.abc import Awaitable, Callable
from html import unescape
from typing import Any
from urllib.parse import urlparse

import httpx

from app.models import Lot
from app.normalize import parse_number
from app.providers.base import Provider, ProviderError
from app.providers.bidcars import Fetch, scrapling_fetch

log = logging.getLogger(__name__)

# Already searched directly by other sources: don't spend page fetches on them.
COVERED_DOMAINS = (
    "copart.com", "copart.ca", "iaai.com", "bid.cars", "hibid.com", "govdeals.com",
    "manheim.com",
)  # fmt: skip
SearchFn = Callable[[str, int], Awaitable[list[dict[str, str]]]]


def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_public_url(url: str) -> bool:
    """Only plain public http(s) pages: never internal addresses (SSRF guard)."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host or "." not in host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True  # a hostname


def is_covered(url: str) -> bool:
    d = domain_of(url)
    return any(d == c or d.endswith("." + c) for c in COVERED_DOMAINS)


# --- search backends -----------------------------------------------------------------


async def firecrawl_search(
    client: httpx.AsyncClient, api_key: str, query: str, limit: int
) -> list[dict[str, str]]:
    resp = await client.post(
        "https://api.firecrawl.dev/v2/search",
        json={"query": query, "limit": limit},
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    )
    if resp.status_code >= 400:
        raise ProviderError(f"web: Firecrawl HTTP {resp.status_code}")
    data = resp.json().get("data") or {}
    items = data.get("web") if isinstance(data, dict) else data  # v2 vs v1 shape
    return [
        {
            "url": i.get("url", ""),
            "title": i.get("title") or "",
            "snippet": i.get("description") or "",
        }
        for i in (items or [])
        if isinstance(i, dict) and i.get("url")
    ]


async def brave_search(
    client: httpx.AsyncClient, api_key: str, query: str, limit: int
) -> list[dict[str, str]]:
    resp = await client.get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": min(limit, 20)},
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        timeout=30,
    )
    if resp.status_code >= 400:
        raise ProviderError(f"web: Brave Search HTTP {resp.status_code}")
    items = ((resp.json().get("web") or {}).get("results")) or []
    return [
        {
            "url": i.get("url", ""),
            "title": i.get("title") or "",
            "snippet": i.get("description") or "",
        }
        for i in items
        if i.get("url")
    ]


# --- page parsing ----------------------------------------------------------------------


_JSONLD_RE = re.compile(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", re.I | re.S)
_META_RE = re.compile(r"<meta\s+[^>]*>", re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _attr(tag: str, name: str) -> str | None:
    m = re.search(rf'{name}\s*=\s*["\']([^"\']*)["\']', tag, re.I)
    return m.group(1) if m else None


def _og(html: str) -> dict[str, str]:
    out = {}
    for tag in _META_RE.findall(html[:200_000]):  # meta tags live in <head>
        prop = _attr(tag, "property") or _attr(tag, "name")
        if prop and prop.startswith("og:"):
            out[prop] = unescape(_attr(tag, "content") or "")
    return out


def _jsonld_vehicle(html: str) -> dict[str, Any]:
    for raw in _JSONLD_RE.findall(html):
        try:
            data = json.loads(raw.strip())
        except ValueError:
            continue
        nodes = data if isinstance(data, list) else data.get("@graph", [data])
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") in ("Vehicle", "Car", "Product"):
                return node
    return {}


def parse_web_page(html: str, url: str, vin: str, title_hint: str = "") -> Lot:
    """Best-effort details from any page that mentions the VIN (lightweight: no DOM tree)."""
    og = _og(html)
    title_m = _TITLE_RE.search(html[:200_000])
    page_title = (og.get("og:title") or (unescape(title_m.group(1)) if title_m else "")
                  or title_hint or "")  # fmt: skip
    page_title = re.sub(r"\s+", " ", page_title).strip()
    v = _jsonld_vehicle(html)
    offers = v.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    brand = v.get("brand")
    make = (brand.get("name") if isinstance(brand, dict) else brand) or v.get("manufacturer")
    year = parse_number(v.get("vehicleModelDate") or v.get("modelDate") or v.get("productionDate"))
    if not year:
        m = re.search(r"\b(19[5-9]\d|20[0-4]\d)\b", page_title)
        year = float(m.group(1)) if m else None
    mileage = v.get("mileageFromOdometer")
    odo = parse_number(mileage.get("value") if isinstance(mileage, dict) else mileage)
    image = og.get("og:image") or (v.get("image") if isinstance(v.get("image"), str) else None)
    domain = domain_of(url)
    return Lot(
        source=domain,
        lot_id=hashlib.sha1(url.encode()).hexdigest()[:12],
        vin=vin,
        year=int(year) if year else None,
        make=str(make) if make else None,
        model=(v.get("model") if isinstance(v.get("model"), str) else None)
        or page_title[:120]
        or None,
        odometer=int(odo) if odo else None,
        current_bid=parse_number(offers.get("price")) if isinstance(offers, dict) else None,
        url=url,
        image_url=image if image and image.startswith("http") else None,
        vin_match="web",
        raw={"kind": "web", "verified": True, "page_title": page_title[:200]},
    )


def snippet_lot(result: dict[str, str], vin: str) -> Lot:
    """Search engine saw the VIN on the page, but we couldn't open it ourselves."""
    title = result.get("title") or domain_of(result["url"])
    return Lot(
        source=domain_of(result["url"]),
        lot_id=hashlib.sha1(result["url"].encode()).hexdigest()[:12],
        vin=vin,
        model=title[:120],
        url=result["url"],
        vin_match="web",
        raw={"kind": "web", "verified": False, "snippet": result.get("snippet", "")[:300]},
    )


# --- provider -------------------------------------------------------------------------


class WebSweepProvider(Provider):
    name = "web"
    supports_keywords = False

    def __init__(
        self,
        backend: str,
        api_key: str,
        results: int = 10,
        max_pages: int = 8,
        page_timeout_s: float = 20.0,
        search: SearchFn | None = None,
        fetch: Fetch | None = None,
    ) -> None:
        self.backend = backend
        self.api_key = api_key
        self.results = results
        self.max_pages = max_pages
        self.page_timeout_s = page_timeout_s
        self._search_fn = search
        self._fetch = fetch or scrapling_fetch
        self._client: httpx.AsyncClient | None = None

    async def _search(self, query: str) -> list[dict[str, str]]:
        if self._search_fn:
            return await self._search_fn(query, self.results)
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=30)
        backend = brave_search if self.backend == "brave" else firecrawl_search
        for attempt in (1, 2):  # one retry: search APIs return the odd 429/5xx
            try:
                return await backend(self._client, self.api_key, query, self.results)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise ProviderError(
                        f"web: search API unreachable ({type(exc).__name__})"
                    ) from exc
            except ProviderError as exc:
                if attempt == 2 or not re.search(r"HTTP (429|5\d\d)", str(exc)):
                    raise
            await asyncio.sleep(1.5)
        return []

    async def _check_page(self, result: dict[str, str], vin: str) -> Lot | None:
        url = result["url"]
        snippet_has_vin = vin in (result.get("title", "") + result.get("snippet", "")).upper()
        try:
            status, final_url, html = await asyncio.wait_for(
                self._fetch(url, self.page_timeout_s), timeout=self.page_timeout_s + 5
            )
        except Exception:  # noqa: BLE001 - blocked/slow pages are normal on the open web
            status, final_url, html = 0, url, ""
        found = status == 200 and re.search(re.escape(vin), html, re.I) is not None
        if found:
            if not is_public_url(final_url):
                return None
            try:
                return parse_web_page(html, final_url, vin, result.get("title", ""))
            except Exception:  # noqa: BLE001
                return snippet_lot(result, vin)
        # Couldn't open it (bot wall, timeout) but the search engine saw the VIN there.
        return snippet_lot(result, vin) if snippet_has_vin else None

    async def search(self, vin: str) -> list[Lot]:
        results = await self._search(f'"{vin}"')
        seen: set[str] = set()
        candidates = []
        for r in results:
            url = r["url"].split("#")[0]
            if url in seen or not is_public_url(url) or is_covered(url):
                continue
            seen.add(url)
            candidates.append({**r, "url": url})
        # Pages whose search snippet already shows the VIN first.
        candidates.sort(key=lambda r: vin not in (r["title"] + r["snippet"]).upper())
        sem = asyncio.Semaphore(2)  # 2 pages at a time keeps memory low on a 512 MB server

        async def run(r: dict[str, str]) -> Lot | None:
            async with sem:
                return await self._check_page(r, vin)

        lots = await asyncio.gather(*(run(r) for r in candidates[: self.max_pages]))
        found = [lot for lot in lots if lot]
        log.info("web sweep for %s: %d results, %d pages mention it", vin, len(results), len(found))
        return found

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
