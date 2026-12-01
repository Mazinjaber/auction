"""Decode a VIN with the free NHTSA vPIC API."""

from __future__ import annotations

import logging
from typing import Any

import httpx

log = logging.getLogger(__name__)

NHTSA_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json"

# our field -> NHTSA field
_FIELDS = {
    "year": "ModelYear",
    "make": "Make",
    "model": "Model",
    "trim": "Trim",
    "body": "BodyClass",
    "drive": "DriveType",
    "fuel": "FuelTypePrimary",
    "cylinders": "EngineCylinders",
    "engine_liters": "DisplacementL",
    "plant_country": "PlantCountry",
}


def _clean(value: Any) -> Any:
    if value is None:
        return None
    s = str(value).strip()
    return None if s in ("", "Not Applicable", "0") else s


async def decode_vin(
    vin: str, client: httpx.AsyncClient | None = None, timeout_s: float = 10.0
) -> dict[str, Any]:
    """Return decoded vehicle info (only non-empty fields). Returns {} on any failure."""
    own = client is None
    client = client or httpx.AsyncClient(timeout=timeout_s)
    try:
        resp = await client.get(NHTSA_URL.format(vin=vin), timeout=timeout_s)
        resp.raise_for_status()
        results = resp.json().get("Results") or []
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        log.warning("NHTSA decode failed for %s: %s", vin, type(exc).__name__)
        return {}
    finally:
        if own:
            await client.aclose()
    if not results:
        return {}
    row = results[0]
    out: dict[str, Any] = {}
    for ours, theirs in _FIELDS.items():
        value = _clean(row.get(theirs))
        if value is not None:
            out[ours] = value
    if "year" in out and str(out["year"]).isdigit():
        out["year"] = int(out["year"])
    if "cylinders" in out and str(out["cylinders"]).isdigit():
        out["cylinders"] = int(out["cylinders"])
    if "engine_liters" in out:
        try:
            out["engine_liters"] = round(float(out["engine_liters"]), 1)
        except ValueError:
            out.pop("engine_liters")
    error_code = str(row.get("ErrorCode") or "0").strip()
    note = _clean(row.get("ErrorText"))
    if note and error_code not in ("0", ""):
        out["nhtsa_note"] = note
    return out
