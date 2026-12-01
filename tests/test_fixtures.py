"""Normalize real-shaped scraper items (README samples now; real captures in Phase 3)."""

import json
from pathlib import Path

import httpx
import respx

from app.aggregator import search_all
from app.normalize import normalize_record
from app.providers.apify import ApifyProvider

FIX = Path(__file__).parent / "fixtures"
URL = "https://api.apify.com/v2/acts/spry_frame~iaai-copart-vehicle-auction-scraper/run-sync-get-dataset-items"


def load(name):
    return json.loads((FIX / name).read_text())


def test_copart_sample():
    lot = normalize_record("copart", load("copart_item_readme_sample.json"))
    assert lot.lot_id == "77830394"
    assert (lot.year, lot.make, lot.model) == (2018, "KIA", "SORENTO")
    assert lot.vin == "5XYPG4A32JG******"
    assert lot.title_type == "SALVAGE TITLE"
    assert lot.damage == "REAR END"
    assert lot.odometer == 82180
    assert lot.current_bid == 0
    assert lot.sale_date.startswith("2026-07-28T00:00:00")
    assert lot.location == "FL - TAMPA SOUTH"
    assert lot.url == "https://www.copart.com/lot/77830394"
    assert lot.image_url.startswith("https://cs.copart.com/")


def test_iaai_sample():
    lot = normalize_record("iaai", load("iaai_item_readme_sample.json"))
    assert lot.lot_id == "45728711"
    assert lot.title_type == "Salvage"
    assert lot.damage == "Front End"
    assert lot.odometer == 116955
    assert lot.location == "Avenel New Jersey"
    assert lot.url.endswith("/45728711")


@respx.mock
async def test_masked_sample_flows_through_search_as_partial_match():
    item = load("iaai_item_readme_sample.json")
    respx.post(URL).mock(return_value=httpx.Response(201, json=[item]))
    p = ApifyProvider(
        "iaai", "spry_frame/iaai-copart-vehicle-auction-scraper", {}, "t", source_field="source"
    )
    res = await search_all([p], "3VWC57BU1KM123456", timeout_s=5)
    assert [lot.key for lot in res.lots] == ["iaai:45728711"]
    assert res.lots[0].vin_match == "partial"
    # a different car with the same first 11 chars is still filtered by visible chars only,
    # which is why the UI labels these "partial VIN".
