"""Turn raw scraper records (any shape) into `Lot` objects."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from app.models import Lot
from app.vin import clean_vin

# Several candidate key names per field, tried in order. Keys are matched
# case-insensitively, and dotted paths ("vehicle.vin") reach into nested dicts.
FIELD_KEYS: dict[str, list[str]] = {
    "lot_id": [
        "lotId", "lot_id", "listingId", "lotNumber", "lot_number", "lotNo", "lot",
        "stockNumber", "stock_number", "salvageId", "salvage_id", "itemId", "ln", "id",
    ],
    "vin": [
        "vin", "maskedVIN", "masked_vin", "fullVin", "full_vin", "vinNumber", "vin_number",
        "fv", "vin_serial", "vinSerial", "vehicle.vin",
    ],
    "year": ["year", "lotYear", "modelYear", "model_year", "vehicleYear", "lcy", "vehicle.year"],
    "make": ["make", "lotMakeDesc", "makeName", "mkn", "manufacturer", "vehicle.make"],
    "model": [
        "model", "lotModelDesc", "modelName", "modelGroup", "model_group", "lm", "mmod",
        "vehicle.model",
    ],
    "damage": [
        "primaryDamage", "primary_damage", "damage", "damageDescription",
        "damage_description", "lossType", "dd",
    ],
    # Not "title": on IAAI that is the vehicle name ("2022 RIVIAN R1T ADVENTURE").
    "title_type": [
        "titleType", "title_type", "saleTitleType", "titleDescription", "title_description",
        "titleDoc", "title_doc", "titleGroupDescription", "titleStatus", "titleCode",
        "documentType", "td",
    ],
    "odometer": [
        "odometer", "odometerReading", "odometer_reading", "mileage", "miles", "orr",
        "meter_reading", "meterReading",
    ],
    "current_bid": [
        "currentBid", "current_bid", "highBid", "high_bid", "bid", "currentPrice", "hb", "price",
    ],
    "buy_now": [
        "buyNowPrice", "buy_now_price", "buyTodayBid", "buyItNowPrice", "buyNow", "buy_now",
        "bnp",
    ],
    "sale_date": [
        "saleDate", "sale_date", "auctionDate", "auction_date", "auctionDateTime",
        "saleDateTime", "liveDate", "ad", "bidCloseDateTime", "end_date", "endDate", "closeDate",
    ],
    "location": [
        "location", "location.name", "saleLocation", "sale_location", "yardName", "yard_name",
        "branch", "branchName", "auctionLocation", "yn",
    ],
    "url": ["url", "lotUrl", "lot_url", "link", "detailUrl", "detail_url", "listingUrl"],
    "image_url": [
        "imageUrl", "image_url", "image", "images", "imageUrls", "image_urls", "photos",
        "thumbnail", "thumbnailUrl", "thumbnail_image", "lotImages", "tims",
    ],
    # Appended to the model when present, e.g. "ACCORD" + "EX" -> "ACCORD EX"
    "trim": ["series", "trim", "trimLevel", "manufacturerTrim"],
}  # fmt: skip

_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
# A full VIN inside free text, e.g. "2012 Mazda5 Wagon VIN: JM1CW2BL0C0141475"
_VIN_IN_TEXT = re.compile(
    r"\b(?=[A-HJ-NPR-Z0-9]*\d)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}\b"
)
_YEAR_AT_START = re.compile(r"^\s*((?:19|20)\d{2})\b")
_TEXT_KEYS = ("title", "vehicleTitle", "name", "lotDescription", "description")
_CITY_STATE_KEYS = (
    ("auctionCity", "auctionState"),
    ("city", "state"),
    ("locationCity", "locationState"),
    ("city", "region"),  # Manheim
)
_DICT_URL_KEYS = ("url", "src", "link", "full", "large", "thumbnail", "value")
# Photo galleries (lists), tried before the single image fields. Copart's "lotImages" are
# real photos (~50 KB); its "thumbnail_image" is a 2.5 KB thumbnail. "lotImagesHd" is
# left out on purpose (~650 KB per photo: too heavy for a phone).
_GALLERY_KEYS = ("lotImages", "images", "imageUrls", "image_urls", "photos", "pictures")
MAX_PHOTOS = 12
_BARE_HOST = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+/", re.I)
# IAAI's resizer serves any size; the scraper gives a 96x72 thumbnail.
_IAAI_RESIZER = "vis.iaai.com/resizer"


def clean_image_url(value: Any) -> str | None:
    """A usable https photo URL, or None. Fixes "//host/x", "host/x" and tiny IAAI sizes."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if url.startswith("//"):
        url = "https:" + url
    elif _BARE_HOST.match(url):
        url = "https://" + url
    if url.lower().startswith("http://"):
        url = "https://" + url[7:]  # an https page can't reliably show http images
    if (
        not url.lower().startswith("https://")
        or len(url) > 2000
        or any(c in url for c in " \n<>\"'")
    ):
        return None
    if _IAAI_RESIZER in url:
        url = re.sub(r"([?&])width=\d+", r"\g<1>width=640", url)
        url = re.sub(r"([?&])height=\d+", r"\g<1>height=480", url)
    return url


IAAI_MAX_PHOTOS = 11  # IAAI numbers photos ~I1~ to ~I11~; the page skips ones that 404


def expand_iaai(photos: list[str]) -> list[str]:
    """IAAI sends photo 1 only; its other photos share the key with ~I2~, ~I3~..."""
    if len(photos) != 1 or _IAAI_RESIZER not in photos[0] or "~I1~" not in photos[0]:
        return photos
    return [photos[0].replace("~I1~", f"~I{n}~") for n in range(1, IAAI_MAX_PHOTOS + 1)]


def pick_photos(record: dict[str, Any]) -> list[str]:
    """Every photo URL in a raw record (gallery lists first), cleaned and de-duplicated."""
    found: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, dict):
            value = next((value[k] for k in _DICT_URL_KEYS if value.get(k)), None)
        url = clean_image_url(value)
        if url and url not in found and len(found) < MAX_PHOTOS:
            found.append(url)

    for key in _GALLERY_KEYS:
        value = _lookup(record, key)
        for item in value if isinstance(value, (list, tuple)) else [value]:
            add(item)
    if found:  # a gallery beats single fields, which are often small thumbnails of it
        return found
    for key in FIELD_KEYS["image_url"]:
        value = _lookup(record, key)
        for item in value if isinstance(value, (list, tuple)) else [value]:
            add(item)
        if found:
            break
    return expand_iaai(found)


def _lookup(record: dict[str, Any], key: str) -> Any:
    """Case-insensitive key lookup; supports dotted paths into nested dicts."""
    cur: Any = record
    for part in key.split("."):
        if not isinstance(cur, dict):
            return None
        if part in cur:
            cur = cur[part]
            continue
        lowered = part.lower()
        match = next((k for k in cur if isinstance(k, str) and k.lower() == lowered), None)
        if match is None:
            return None
        cur = cur[match]
    return cur


def _first(value: Any) -> Any:
    """First item of a list; a URL-ish value from a dict; the value itself otherwise."""
    if isinstance(value, (list, tuple)):
        value = next((v for v in value if v not in (None, "", [], {})), None)
    if isinstance(value, dict):
        for k in _DICT_URL_KEYS:
            if value.get(k):
                return value[k]
        return None
    return value


def _pick(record: dict[str, Any], field_name: str) -> Any:
    for key in FIELD_KEYS[field_name]:
        value = _first(_lookup(record, key))
        if value not in (None, ""):
            return value
    return None


def parse_number(value: Any) -> float | None:
    """Pull a number out of things like '184,500 mi' or '$1,250.00'."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = _NUM_RE.search(str(value).replace(",", ""))
    return float(m.group()) if m else None


def _to_int(value: Any) -> int | None:
    n = parse_number(value)
    return int(n) if n is not None else None


def _to_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def parse_sale_date(value: Any) -> str | None:
    """Return ISO 8601 if the value is parseable (epoch s/ms or ISO-ish), else the raw string."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = float(value)
        if ts > 1e11:  # milliseconds
            ts /= 1000
        try:
            return datetime.fromtimestamp(ts, tz=UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    s = str(value).strip()
    if s.isdigit():
        return parse_sale_date(int(s))
    parsed = to_datetime(s)
    return parsed.isoformat() if parsed else s


def to_datetime(value: str | None) -> datetime | None:
    """Best-effort parse of a sale date string; None when unknown."""
    if not value:
        return None
    # IAAI uses narrow/no-break spaces, e.g. "12/1/2026 8:30:00\u202fAM +00:00"
    s = " ".join(value.replace("\u202f", " ").replace("\xa0", " ").split()).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = None
        for fmt in (
            "%m/%d/%Y %I:%M:%S %p %z",
            "%m/%d/%Y %I:%M:%S %p",
            "%m/%d/%Y %I:%M %p",
            "%m/%d/%Y %H:%M",
            "%m/%d/%Y",
            "%Y-%m-%d %H:%M:%S",
        ):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def normalize_record(source: str, record: dict[str, Any]) -> Lot | None:
    """Map one raw scraper record to a Lot. Returns None when there's no lot id."""
    if not isinstance(record, dict):
        return None
    lot_id = _to_str(_pick(record, "lot_id"))
    if not lot_id:
        return None
    texts = [str(record[k]) for k in _TEXT_KEYS if isinstance(record.get(k), str)]
    vin = _to_str(_pick(record, "vin"))
    if not vin:  # HiBid-style listings only mention the VIN in the title/description
        found = next(
            (m.group() for t in texts for m in [_VIN_IN_TEXT.search(t.upper())] if m), None
        )
        vin = found
    year = _to_int(_pick(record, "year"))
    if year is None and texts:
        m = _YEAR_AT_START.match(texts[0])
        year = int(m.group(1)) if m else None
    model = _to_str(_pick(record, "model"))
    trim = _to_str(_pick(record, "trim"))
    if model and trim and trim.lower() not in model.lower():
        model = f"{model} {trim}"
    buy_now = parse_number(_pick(record, "buy_now"))
    make = _to_str(_pick(record, "make"))
    if not make and not model and texts:  # no structured fields: show the cleaned title
        model = (
            re.sub(r"\s*VIN\s*[:#]?\s*[A-Z0-9]{17}\s*", " ", texts[0], flags=re.I).strip() or None
        )
        if model and year and model.startswith(str(year)):
            model = model[4:].strip() or None
    location = _to_str(_pick(record, "location"))
    if not location:
        pairs = [
            [_to_str(record.get(city_key)), _to_str(record.get(state_key))]
            for city_key, state_key in _CITY_STATE_KEYS
        ]
        # Prefer a complete "city, state"; fall back to whatever part exists.
        best = next((p for p in pairs if all(p)), None) or next((p for p in pairs if any(p)), None)
        if best:
            location = ", ".join(x for x in best if x)
    return Lot(
        source=source,
        lot_id=lot_id,
        vin=clean_vin(vin) or None,
        year=year if year and 1900 < year < 2100 else None,
        make=make,
        model=model,
        damage=_to_str(_pick(record, "damage")),
        title_type=_to_str(_pick(record, "title_type")),
        odometer=_to_int(_pick(record, "odometer")),
        current_bid=parse_number(_pick(record, "current_bid")),
        buy_now=buy_now if buy_now and buy_now > 0 else None,  # 0 = no buy-now offer
        sale_date=parse_sale_date(_pick(record, "sale_date")),
        location=location,
        url=_to_str(_pick(record, "url")),
        photos=pick_photos(record),
        raw=record,
    )
