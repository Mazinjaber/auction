"""bid.cars provider, scraped with Scrapling.

bid.cars mirrors Copart and IAAI lots with FULL VINs (the auctions themselves mask the
last 6 characters) and keeps recently sold lots too. A VIN search on bid.cars redirects
straight to the matching lot page, which carries a schema.org `Vehicle` JSON-LD block.

Lot ids on bid.cars are "<auction>-<lot number>": 1 = Copart, 0 = IAAI. We map them back
to `copart:<lot>` / `iaai:<lot>` so results merge (dedupe) with the other Copart source.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.models import Lot
from app.normalize import clean_image_url, parse_number, parse_sale_date
from app.providers.base import Provider, ProviderError

log = logging.getLogger(__name__)

SEARCH_URL = "https://bid.cars/en/search/results?search-type=typing&query={vin}"
LOT_URL = "https://bid.cars/en/lot/{code}-{lot}"
AUCTIONS = {"0": "iaai", "1": "copart"}
CODES = {v: k for k, v in AUCTIONS.items()}
_LOT_RE = re.compile(r"/lot/(\d)-(\d+)")
_LOCATION_RE = re.compile(r"Location:\s*([^|➡]+?)(?:,\s*USA)?\s*(?:\||$)")
_ODOMETER_RE = re.compile(r"Odometer:\s*([\d\s.,]+)\s*(mi|km)")
_DOC_RE = re.compile(r"Sale Document:\s*(.+?)(?:\s+Estimated|\s+Seller:|$)")
RETRY_STATUSES = {403, 429, 503}

# (status, final_url, html)
FetchResult = tuple[int, str, str]
Fetch = Callable[[str, float], Awaitable[FetchResult]]


def _quiet_scrapling() -> None:
    """Scrapling attaches its own INFO handler on import (one log line per page, printed
    twice). Keep only warnings and route them through our logging setup."""
    lg = logging.getLogger("scrapling")
    lg.setLevel(logging.WARNING)
    lg.handlers = []
    lg.propagate = True


MAX_PAGE_BYTES = 1_500_000  # keep memory bounded on small servers (512 MB)


async def scrapling_fetch(
    url: str, timeout_s: float, max_bytes: int = MAX_PAGE_BYTES
) -> FetchResult:
    """Fetch with Scrapling's HTTP fetcher (browser-like TLS fingerprint, no real browser).
    Pages are cut at `max_bytes`: a VIN and the data we read sit near the top."""
    from scrapling.fetchers import AsyncFetcher  # imported lazily: heavy module

    _quiet_scrapling()

    resp = await AsyncFetcher.get(
        url, impersonate="chrome", timeout=timeout_s, follow_redirects=True, retries=1
    )
    body = resp.body[:max_bytes]
    return resp.status, str(resp.url), body.decode("utf-8", "ignore")


def _vehicle_jsonld(html: str) -> dict[str, Any] | None:
    from scrapling.parser import Selector

    for raw in Selector(html).css('script[type="application/ld+json"]::text').getall():
        if '"Vehicle"' not in raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Vehicle":
            return data
    return None


def _page_text(html: str) -> str:
    from scrapling.parser import Selector

    return re.sub(r"\s+", " ", " ".join(Selector(html).css("body *::text").getall()))


def parse_bidcars_lot(html: str, url: str) -> Lot | None:
    """Turn a bid.cars lot page into a Lot (None if it isn't a lot page)."""
    m = _LOT_RE.search(url)
    vehicle = _vehicle_jsonld(html)
    if not m or not vehicle:
        return None
    auction_code, lot_no = m.groups()
    source = AUCTIONS.get(auction_code, "bidcars")
    desc = str(vehicle.get("description") or "")
    name = str(vehicle.get("name") or "").split("|")[0].strip()  # "2014 Ford Explorer, Limited"
    model = vehicle.get("model")
    trim = name.split(",", 1)[1].strip() if "," in name else ""
    if model and trim and trim.lower() not in str(model).lower():
        model = f"{model} {trim}"
    loc = _LOCATION_RE.search(desc)
    odo = _ODOMETER_RE.search(desc)
    doc = _DOC_RE.search(_page_text(html))
    offers = vehicle.get("offers") or {}
    year = parse_number(vehicle.get("productionDate") or vehicle.get("modelDate"))
    official = f"https://www.copart.com/lot/{lot_no}" if source == "copart" else None
    images = vehicle.get("image")
    photos = [
        u for u in map(clean_image_url, images if isinstance(images, list) else [images]) if u
    ]
    return Lot(
        source=source,
        lot_id=lot_no,
        vin=str(vehicle.get("vehicleIdentificationNumber") or "").upper() or None,
        year=int(year) if year else None,
        make=(vehicle.get("brand") or {}).get("name") or vehicle.get("manufacturer"),
        model=model,
        damage=vehicle.get("knownVehicleDamages"),
        title_type=doc.group(1).strip() if doc else None,
        odometer=int(re.sub(r"\D", "", odo.group(1))) if odo else None,
        current_bid=parse_number(offers.get("price")),
        sale_date=parse_sale_date(vehicle.get("purchaseDate")),
        location=loc.group(1).strip() if loc else None,
        url=official or vehicle.get("url") or url,
        photos=list(dict.fromkeys(photos))[:12],
        raw={"via": "bid.cars", "bidcars_url": vehicle.get("url") or url, "vehicle": vehicle},
    )


class BidCarsProvider(Provider):
    name = "bidcars"
    supports_keywords = False  # VIN lookup only
    fast_ok = True  # free (our own scraping)

    def __init__(self, timeout_s: float = 30.0, attempts: int = 3, fetch: Fetch | None = None):
        self.timeout_s = timeout_s
        self.attempts = attempts
        self._fetch = fetch or scrapling_fetch

    async def _get(self, url: str) -> FetchResult:
        """Fetch with retries on brief anti-bot blocks (403/429/503)."""
        status, final_url, html = 0, url, ""
        for attempt in range(self.attempts):
            try:
                status, final_url, html = await self._fetch(url, self.timeout_s)
            except Exception as exc:  # network/TLS errors from curl
                if attempt == self.attempts - 1:
                    raise ProviderError(f"bidcars: network error ({type(exc).__name__})") from exc
                await asyncio.sleep(1 + attempt)
                continue
            if status not in RETRY_STATUSES:
                break
            await asyncio.sleep(1 + attempt)  # brief anti-bot block: wait and retry
        if status in RETRY_STATUSES:
            raise ProviderError(f"bidcars: blocked (HTTP {status}) after {self.attempts} tries")
        return status, final_url, html

    async def search(self, vin: str) -> list[Lot]:
        status, final_url, html = await self._get(SEARCH_URL.format(vin=vin))
        if status >= 400:
            raise ProviderError(f"bidcars: HTTP {status}")
        if "/lot/" not in final_url:
            return []  # no redirect to a lot page = bid.cars has no lot with this exact VIN
        lot = parse_bidcars_lot(html, final_url)
        return [lot] if lot else []

    async def full_vin_for(self, lot: Lot) -> str | None:
        """Full VIN of a Copart/IAAI lot whose VIN the auction masks (None if unknown)."""
        code = CODES.get(lot.source)
        if code is None:
            return None
        status, final_url, html = await self._get(LOT_URL.format(code=code, lot=lot.lot_id))
        if status != 200:
            return None  # e.g. 410: bid.cars doesn't carry this lot
        parsed = parse_bidcars_lot(html, final_url)
        return parsed.vin if parsed and parsed.vin and len(parsed.vin) == 17 else None
