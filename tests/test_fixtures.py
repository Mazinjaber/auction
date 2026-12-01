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
    assert (lot.year, lot.make, lot.model) == (2018, "KIA", "SORENTO LX")  # + series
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


# --- Real items captured in Phase 3 (2026-12-01) ------------------------------


def test_real_copart_item_memo23():
    lot = normalize_record("copart", load("copart_item.json"))
    assert lot.key == "copart:26503690"
    assert lot.vin == "1G1RD6S52GU******"
    assert (lot.year, lot.make, lot.model) == (2016, "CHEVROLET", "VOLT")
    assert lot.damage == "FRONT END"
    assert lot.odometer == 84454
    assert lot.current_bid == 0 and lot.buy_now is None  # buyTodayBid 0 = no buy-now
    assert lot.location == "CA - SAN DIEGO"
    assert lot.url == "https://www.copart.com/lot/26503690"
    assert lot.image_url.startswith("https://c-static.copart.com/")


def test_real_iaai_item_crawloop():
    lot = normalize_record("iaai", load("iaai_item.json"))
    assert lot.key == "iaai:46548641"  # stock number, what IAAI shows buyers
    assert lot.vin == "7FCTGAAA7NN******"
    assert (lot.year, lot.make, lot.model) == (2022, "RIVIAN", "R1T ADVENTURE")
    assert lot.title_type == "Salvage"  # not the vehicle "title" text
    assert lot.damage == "REAR"
    assert lot.sale_date.startswith("2026-12-01T14:30:00")
    assert lot.location == "Dayton (OH)"
    assert lot.buy_now is None  # buyNow: false
    assert lot.url == "https://www.iaai.com/VehicleDetail/47049075~US"
    assert lot.image_url.startswith("https://vis.iaai.com/")


def test_iaai_narrow_space_date():
    from app.normalize import parse_sale_date

    assert parse_sale_date("12/1/2026 8:30:00 AM +00:00") == "2026-12-01T08:30:00+00:00"


def test_real_items_match_through_search_filter():
    from app.vin import vin_matches

    assert vin_matches("1G1RD6S52GU123456", load("copart_item.json")["maskedVIN"])
    assert not vin_matches("1G1RD6S52GA123456", load("copart_item.json")["maskedVIN"])
