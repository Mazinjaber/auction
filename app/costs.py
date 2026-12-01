"""Landed-cost calculator: bid + auction fees + buyer's premium + transport + extras.

These are ESTIMATES. Auction fee tables change and depend on the buyer's account,
title type and payment method, so the UI lets users edit every number. The tables
below are simplified from the auctions' public fee charts for non-member buyers.
"""

from __future__ import annotations

import math
import re
from typing import Any

# (max sale price, fee). Simplified tiers; the last tier is a percentage of the bid.
FEE_TIERS: dict[str, list[tuple[float, float]]] = {
    "copart": [
        (99.99, 25), (499.99, 155), (999.99, 300), (1499.99, 400), (1999.99, 475),
        (3999.99, 600), (5999.99, 700), (7999.99, 800), (9999.99, 900), (14999.99, 1000),
    ],
    "iaai": [
        (99.99, 25), (499.99, 160), (999.99, 300), (1499.99, 410), (1999.99, 485),
        (3999.99, 620), (5999.99, 720), (7999.99, 820), (9999.99, 920), (14999.99, 1020),
    ],
}  # fmt: skip
OVER_TOP_TIER_PCT = {"copart": 0.075, "iaai": 0.075}
# Flat fees most buyers pay on top (gate/environmental/virtual-bid), approximate.
FLAT_FEES = {"copart": 140.0, "iaai": 155.0}
# Typical buyer's premium on public auction platforms when the listing doesn't say.
DEFAULT_PREMIUM_PCT = {"hibid": 10.0, "govdeals": 12.5}

# Approximate geographic centers of US states (lat, lon) for transport distance.
STATE_CENTERS: dict[str, tuple[float, float]] = {
    "AL": (32.8, -86.8), "AK": (61.4, -152.3), "AZ": (34.2, -111.7), "AR": (34.9, -92.4),
    "CA": (36.8, -119.4), "CO": (39.0, -105.5), "CT": (41.6, -72.7), "DE": (39.0, -75.5),
    "DC": (38.9, -77.0), "FL": (28.6, -82.4), "GA": (32.7, -83.4), "HI": (20.8, -156.3),
    "ID": (44.4, -114.6), "IL": (40.0, -89.2), "IN": (39.9, -86.3), "IA": (42.1, -93.5),
    "KS": (38.5, -98.4), "KY": (37.5, -85.3), "LA": (31.1, -92.0), "ME": (45.4, -69.2),
    "MD": (39.0, -76.8), "MA": (42.3, -71.8), "MI": (44.3, -85.4), "MN": (46.3, -94.3),
    "MS": (32.7, -89.7), "MO": (38.4, -92.5), "MT": (47.0, -109.6), "NE": (41.5, -99.8),
    "NV": (39.3, -116.6), "NH": (43.7, -71.6), "NJ": (40.2, -74.7), "NM": (34.4, -106.1),
    "NY": (42.9, -75.5), "NC": (35.6, -79.4), "ND": (47.5, -100.5), "OH": (40.3, -82.8),
    "OK": (35.6, -97.5), "OR": (43.9, -120.6), "PA": (40.9, -77.8), "RI": (41.7, -71.5),
    "SC": (33.9, -80.9), "SD": (44.4, -100.2), "TN": (35.9, -86.4), "TX": (31.5, -99.3),
    "UT": (39.3, -111.7), "VT": (44.1, -72.7), "VA": (37.5, -78.9), "WA": (47.4, -120.5),
    "WV": (38.6, -80.6), "WI": (44.6, -89.9), "WY": (43.0, -107.6),
}  # fmt: skip
STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}  # fmt: skip
# Approximate city centers (lat, lon): Texas auction yards, government sellers and metros.
CITY_COORDS: dict[str, tuple[float, float]] = {
    "Houston, TX": (29.76, -95.37),
    "Dallas, TX": (32.78, -96.80),
    "Fort Worth, TX": (32.76, -97.33),
    "San Antonio, TX": (29.42, -98.49),
    "Austin, TX": (30.27, -97.74),
    "El Paso, TX": (31.76, -106.49),
    "Amarillo, TX": (35.22, -101.83),
    "Lubbock, TX": (33.58, -101.86),
    "Abilene, TX": (32.45, -99.73),
    "Midland, TX": (32.00, -102.08),
    "Odessa, TX": (31.85, -102.37),
    "Andrews, TX": (32.32, -102.55),
    "Corpus Christi, TX": (27.80, -97.40),
    "McAllen, TX": (26.20, -98.23),
    "Brownsville, TX": (25.90, -97.50),
    "Laredo, TX": (27.51, -99.51),
    "Waco, TX": (31.55, -97.15),
    "Tyler, TX": (32.35, -95.30),
    "Longview, TX": (32.50, -94.74),
    "Lufkin, TX": (31.34, -94.73),
    "Beaumont, TX": (30.08, -94.13),
    "Wichita Falls, TX": (33.91, -98.49),
    "San Angelo, TX": (31.46, -100.44),
    "Killeen, TX": (31.12, -97.73),
    "Temple, TX": (31.10, -97.34),
    "Bryan, TX": (30.67, -96.37),
    "College Station, TX": (30.63, -96.33),
    "Victoria, TX": (28.81, -97.00),
    "Grand Prairie, TX": (32.75, -97.00),
    "Arlington, TX": (32.74, -97.11),
    "Denton, TX": (33.21, -97.13),
    "McKinney, TX": (33.20, -96.64),
    "Conroe, TX": (30.31, -95.46),
    "Pasadena, TX": (29.69, -95.21),
    "Baytown, TX": (29.74, -94.98),
    "Galveston, TX": (29.30, -94.80),
    "Texarkana, TX": (33.43, -94.05),
    "Sherman, TX": (33.64, -96.61),
    "New Braunfels, TX": (29.70, -98.12),
    "Round Rock, TX": (30.51, -97.68),
    "Weatherford, TX": (32.76, -97.80),
    "Sarita, TX": (27.22, -97.79),
    "Kingsville, TX": (27.52, -97.86),
    "Harlingen, TX": (26.19, -97.70),
    "Del Rio, TX": (29.36, -100.90),
    "Big Spring, TX": (32.25, -101.48),
    "Nacogdoches, TX": (31.60, -94.66),
    "Huntsville, TX": (30.72, -95.55),
    "Palestine, TX": (31.76, -95.63),
}
# Longest names first so "College Station" wins over shorter overlaps.
_CITY_NAMES = sorted(((name.split(",")[0].upper(), name) for name in CITY_COORDS),
                     key=lambda x: -len(x[0]))  # fmt: skip
_STATE_PATTERNS = (
    re.compile(r"^([A-Z]{2})\s*-\s"),  # "TX - HOUSTON" (Copart)
    re.compile(r"\(([A-Z]{2})\)"),  # "Providence (RI)" (bid.cars / IAAI)
    re.compile(r",\s*([A-Z]{2})\b"),  # "Inverness, FL" (HiBid / GovDeals)
)


def state_from_location(location: str | None) -> str | None:
    """Pull a US state code out of the location formats our sources use."""
    if not location:
        return None
    for pattern in _STATE_PATTERNS:
        m = pattern.search(location.strip())
        if m and m.group(1) in STATE_CENTERS:
            return m.group(1)
    return None


def mentions_state(text: str | None, states: frozenset[str]) -> bool:
    """Does free text (a web page title/snippet) mention one of these states?"""
    if not text:
        return False
    for code in states:
        name = STATE_NAMES.get(code)
        if (name and re.search(rf"\b{re.escape(name)}\b", text, re.I)) or re.search(
            rf"(?:,|\()\s*{code}\b", text
        ):
            return True
    return False


def city_from_location(location: str | None) -> str | None:
    """Find a known city in a location string ("TX - HOUSTON EAST" -> "Houston, TX")."""
    if not location:
        return None
    upper = location.upper()
    state = state_from_location(location)
    for short, full in _CITY_NAMES:
        if re.search(rf"\b{re.escape(short)}\b", upper) and (not state or full.endswith(state)):
            return full
    return None


def _miles_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    (lat1, lon1), (lat2, lon2) = a, b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * 3958.8 * math.asin(math.sqrt(a)) * 1.2)


def road_miles(from_state: str, to_state: str) -> float:
    """Great-circle distance between state centers x 1.2 (roads aren't straight)."""
    return _miles_between(STATE_CENTERS[from_state], STATE_CENTERS[to_state])


def place_point(city: str | None, state: str | None) -> tuple[float, float] | None:
    if city and city in CITY_COORDS:
        return CITY_COORDS[city]
    return STATE_CENTERS.get(state or "")


def auction_fee(source: str, bid: float) -> float:
    tiers = FEE_TIERS.get(source)
    if not tiers:
        return 0.0
    for max_price, fee in tiers:
        if bid <= max_price:
            return float(fee) + FLAT_FEES.get(source, 0.0)
    return round(bid * OVER_TOP_TIER_PCT[source] + FLAT_FEES.get(source, 0.0), 2)


def transport_cost(miles: float, rate: float, rate_long: float, minimum: float) -> float:
    if miles <= 0:
        return 0.0
    cost = miles * (rate if miles <= 1000 else rate_long)
    return round(max(cost, minimum), 2)


def estimate(
    *,
    source: str,
    bid: float,
    location: str | None,
    to_state: str | None,
    to_city: str | None = None,
    buyer_premium_pct: float | None = None,
    auction_fee_override: float | None = None,
    transport_override: float | None = None,
    other_fees: float = 0.0,
    tax_pct: float = 0.0,
    shipping: float = 0.0,
    rate: float = 0.90,
    rate_long: float = 0.65,
    minimum: float = 200.0,
) -> dict[str, Any]:
    """Return a cost breakdown. Any override replaces the estimated number."""
    base = source.split("_")[0]  # copart_ca -> copart
    fee = auction_fee_override if auction_fee_override is not None else auction_fee(base, bid)
    pct = buyer_premium_pct
    if pct is None:
        pct = DEFAULT_PREMIUM_PCT.get(base, 0.0)
    premium = round(bid * pct / 100, 2)
    from_state = state_from_location(location)
    from_city = city_from_location(location)
    if to_city and to_city in CITY_COORDS:
        to_state = to_city.rsplit(", ", 1)[1]
    miles = None
    src, dst = place_point(from_city, from_state), place_point(to_city, to_state)
    if transport_override is not None:
        transport = transport_override
    elif src and dst:
        miles = _miles_between(src, dst)
        # Same city/state center: still a local tow, so charge the minimum.
        transport = transport_cost(miles, rate, rate_long, minimum) if miles else minimum
    else:
        transport = 0.0
    tax = round((bid + fee + premium) * tax_pct / 100, 2)
    total = round(bid + fee + premium + transport + other_fees + tax + shipping, 2)
    return {
        "bid": bid,
        "auction_fee": round(fee, 2),
        "buyer_premium_pct": pct,
        "buyer_premium": premium,
        "transport": transport,
        "transport_miles": miles,
        "from_state": from_state,
        "from_city": from_city,
        "to_state": to_state,
        "to_city": to_city if to_city in CITY_COORDS else None,
        "other_fees": other_fees,
        "tax_pct": tax_pct,
        "tax": tax,
        "shipping": shipping,
        "total": total,
        "note": "Estimate only. Auction fees vary by account, title and payment method.",
    }
