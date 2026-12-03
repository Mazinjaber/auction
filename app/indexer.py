"""Our own VIN index for sites whose search can't find a VIN.

Public Surplus (government surplus: Texas Facilities Commission incl. TxDOT vehicles,
cities, counties, school districts) only searches listing titles, and search engines
barely index it. So we politely crawl its vehicle ("Motor Pool") listings per state with
Scrapling, read each listing's VIN, and store them. robots.txt allows this; we pause
between requests and only fetch the listing pages themselves.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import IndexedListing, utcnow
from app.models import Lot
from app.normalize import parse_number
from app.providers.base import Provider
from app.providers.bidcars import Fetch, scrapling_fetch

log = logging.getLogger(__name__)

PS_BASE = "https://www.publicsurplus.com/sms"
PS_SEARCH = (
    PS_BASE + "/browse/search?posting=y&catId=4&region=all,{state}&page={page}&sortBy=timeLeft"
)
PS_LOT = PS_BASE + "/auction/view?auc={auc}"
_AUC_RE = re.compile(r"auc=(\d+)")
_VIN = r"(?=[A-HJ-NPR-Z0-9]*\d)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}"
_TZ = {"EST": -5, "EDT": -4, "CST": -6, "CDT": -5, "MST": -7, "MDT": -6, "PST": -8, "PDT": -7,
       "AKST": -9, "AKDT": -8, "HST": -10}  # fmt: skip


def _text(html: str) -> str:
    from scrapling.parser import Selector

    return re.sub(r"\s+", " ", " ".join(Selector(html).css("body *::text").getall()))


def listing_ids(html: str) -> list[str]:
    return list(dict.fromkeys(_AUC_RE.findall(html)))


def _end_time(text: str) -> str | None:
    m = re.search(
        r"Auction Ends\s+([A-Z][a-z]{2} \d{1,2}, \d{4} \d{1,2}:\d{2} [AP]M)\s+([A-Z]{3,4})", text
    )
    if not m:
        return None
    try:
        local = datetime.strptime(m.group(1), "%b %d, %Y %I:%M %p")
    except ValueError:
        return None
    offset = _TZ.get(m.group(2), 0)
    return local.replace(tzinfo=timezone(timedelta(hours=offset))).isoformat()


# Listing photos: small "thumb-b" previews (~2 KB) on the page; "thumb" is the ~70 KB photo.
# This CDN address is stable (it redirects to a short-lived signed link), so it can be stored.
_PS_PHOTO = re.compile(r"/sms/docviewer/cdnaucdoc/thumb-b/(\d+)/(\d+)")
PS_PHOTO_URL = "https://d37qv0n5b4mbzm.cloudfront.net/sms/docviewer/cdnaucdoc/thumb/{auc}/{doc}"


def publicsurplus_photos(html: str, auc: str, limit: int = 12) -> list[str]:
    docs = [doc for a, doc in _PS_PHOTO.findall(html) if a == auc]
    return [PS_PHOTO_URL.format(auc=auc, doc=doc) for doc in dict.fromkeys(docs)][:limit]


def parse_publicsurplus(html: str, auc: str) -> Lot | None:
    """A Public Surplus listing page -> Lot (None when it has no VIN)."""
    text = _text(html)
    vin_m = re.search(r"VIN:?\s*(" + _VIN + r")\b", text.upper()) or re.search(
        r"\b(" + _VIN + r")\b", text.upper()
    )
    if not vin_m:
        return None
    title_m = re.search(r"Auction #\d+ - (.+?) Time Left", text)
    year = re.search(r"\bYear:\s*((?:19|20)\d{2})\b", text)
    # Values end where the next "Label:" starts (field order differs between sellers).
    next_label = r"(?=\s+[A-Z][A-Za-z #/()-]{1,25}:|$)"
    make = re.search(r"\bMake:\s*(.+?)" + next_label, text)
    model = re.search(r"\bModel:\s*(.+?)" + next_label, text)
    miles = re.search(r"\bMileage:\s*([\d,]+)", text)
    price = re.search(r"Current Price:\s*\$([\d,\.]+)", text)
    loc = re.search(r"Pick-up Location\s+(.+?)\s*\[\s*(.+?)\s*\]", text)
    location = None
    if loc:  # "<agency/yard>" + "[ street City, ST 12345 ]" -> "<agency/yard>, ST"
        st = re.search(r",\s*([A-Z]{2})\s+\d{5}", loc.group(2))
        name = loc.group(1).strip()[:80]
        location = f"{name}, {st.group(1)}" if st else name
    title = title_m.group(1).strip() if title_m else None
    return Lot(
        source="publicsurplus",
        lot_id=auc,
        vin=vin_m.group(1),
        year=int(year.group(1)) if year else None,
        make=make.group(1).strip().title() if make else None,
        model=(model.group(1).strip() if model else None) or title,
        odometer=int(miles.group(1).replace(",", "")) if miles else None,
        current_bid=parse_number(price.group(1)) if price else None,
        sale_date=_end_time(text),
        location=location,
        url=PS_LOT.format(auc=auc),
        photos=publicsurplus_photos(html, auc),
        raw={"title": title, "pickup_address": loc.group(2)[:160] if loc else None},
    )


async def crawl_publicsurplus(
    states: list[str],
    fetch: Fetch | None = None,
    delay_s: float = 1.0,
    max_pages: int = 40,
    timeout_s: float = 30.0,
) -> list[Lot]:
    """Walk the vehicle listings of each state and read every listing's VIN."""
    fetch = fetch or scrapling_fetch
    ids: list[str] = []
    for state in states:
        for page in range(max_pages):
            status, _url, html = await fetch(PS_SEARCH.format(state=state, page=page), timeout_s)
            new = [i for i in listing_ids(html) if i not in ids] if status == 200 else []
            if not new:
                break
            ids += new
            await asyncio.sleep(delay_s)
    lots: list[Lot] = []
    for auc in ids:
        try:
            status, _url, html = await fetch(PS_LOT.format(auc=auc), timeout_s)
            lot = parse_publicsurplus(html, auc) if status == 200 else None
            if lot:
                lots.append(lot)
        except Exception as exc:  # noqa: BLE001 - one listing must not stop the crawl
            log.info("publicsurplus listing %s failed: %s", auc, type(exc).__name__)
        await asyncio.sleep(delay_s)
    log.info("publicsurplus crawl: %d listings, %d with a VIN (%s)", len(ids), len(lots), states)
    return lots


def store_index(session: Session, source: str, lots: list[Lot]) -> dict[str, int]:
    """Upsert crawled listings; listings of `source` not seen this time become inactive."""
    now = utcnow()
    rows = {r.lot_id: r for r in session.scalars(select(IndexedListing).where(
        IndexedListing.source == source))}  # fmt: skip
    seen = set()
    added = 0
    for lot in lots:
        seen.add(lot.lot_id)
        row = rows.get(lot.lot_id)
        if row is None:
            row = IndexedListing(source=source, lot_id=lot.lot_id, vin=lot.vin, first_seen=now)
            session.add(row)
            added += 1
        row.vin, row.data, row.active, row.last_seen = lot.vin, lot.to_dict(), True, now
    gone = [lid for lid in rows if lid not in seen]
    if gone and lots:  # an empty crawl (site down) must not wipe the index
        session.execute(
            update(IndexedListing)
            .where(IndexedListing.source == source, IndexedListing.lot_id.in_(gone))
            .values(active=False)
        )
    session.commit()
    return {"listings": len(lots), "new": added, "ended": len(gone) if lots else 0}


class IndexProvider(Provider):
    """Searches our own crawled index (free and instant)."""

    supports_keywords = False
    fast_ok = True  # reads our own database

    def __init__(self, name: str) -> None:
        self.name = name
        self.session_factory = None  # set at app startup, once the database is ready

    async def search(self, vin: str) -> list[Lot]:
        if self.session_factory is None:
            return []
        with self.session_factory() as session:
            rows = session.scalars(
                select(IndexedListing).where(
                    IndexedListing.source == self.name,
                    IndexedListing.vin == vin,
                    IndexedListing.active.is_(True),
                )
            )
            return [Lot.from_dict(r.data) for r in rows]
