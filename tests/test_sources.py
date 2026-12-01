"""New sources: bid.cars (Scrapling), HiBid, GovDeals, Copart Canada; vin11 templates."""

import json
from pathlib import Path

import httpx
import pytest
import respx

from app.aggregator import search_all, search_keywords_all
from app.config import Settings
from app.normalize import normalize_record
from app.providers.apify import ApifyProvider
from app.providers.base import ProviderError
from app.providers.bidcars import SEARCH_URL, BidCarsProvider, parse_bidcars_lot
from app.registry import build_providers

FIX = Path(__file__).parent / "fixtures"
LOT_URL = "https://bid.cars/en/lot/0-45882107/2014-Ford-Explorer-1FM5K8F85EGB39580"
VIN = "1FM5K8F85EGB39580"


def bidcars_html():
    return (FIX / "bidcars_lot.html").read_text()


def test_parse_bidcars_lot_real_page():
    lot = parse_bidcars_lot(bidcars_html(), LOT_URL)
    assert lot.key == "iaai:45882107"  # 0- prefix = IAAI, merges with other IAAI results
    assert lot.vin == VIN
    assert (lot.year, lot.make, lot.model) == (2014, "Ford", "Explorer Limited")
    assert lot.damage == "Front end"
    assert lot.odometer == 178749  # "178 749 mi" (space as thousands separator)
    assert lot.location == "Providence (RI)"
    assert lot.sale_date.startswith("2026-12-01")
    assert lot.title_type == "Salvage (Rhode island) - repairable"
    assert lot.current_bid == 25
    assert lot.url == LOT_URL and lot.image_url.startswith("https://images.bid.cars/")


def test_parse_copart_prefix_links_to_copart():
    url = "https://bid.cars/en/lot/1-63199206/2017-Ford-Explorer-X"
    lot = parse_bidcars_lot(bidcars_html(), url)
    assert lot.key == "copart:63199206" and lot.url == "https://www.copart.com/lot/63199206"


def test_parse_non_lot_page():
    assert parse_bidcars_lot("<html></html>", LOT_URL) is None
    assert parse_bidcars_lot(bidcars_html(), "https://bid.cars/en/search/results?x=1") is None


def fake_fetch(responses):
    calls = []

    async def fetch(url, timeout_s):
        calls.append(url)
        return responses[min(len(calls), len(responses)) - 1]

    fetch.calls = calls
    return fetch


async def test_bidcars_provider_redirect_to_lot():
    fetch = fake_fetch([(200, LOT_URL, bidcars_html())])
    lots = await BidCarsProvider(fetch=fetch).search(VIN)
    assert [x.key for x in lots] == ["iaai:45882107"]
    assert fetch.calls == [SEARCH_URL.format(vin=VIN)]


async def test_bidcars_no_match_returns_empty():
    fetch = fake_fetch([(200, SEARCH_URL.format(vin=VIN), "<html>results</html>")])
    assert await BidCarsProvider(fetch=fetch).search(VIN) == []


async def test_bidcars_retries_after_block(monkeypatch):
    monkeypatch.setattr("app.providers.bidcars.asyncio.sleep", _no_sleep)
    fetch = fake_fetch([(403, LOT_URL, ""), (200, LOT_URL, bidcars_html())])
    lots = await BidCarsProvider(fetch=fetch).search(VIN)
    assert len(lots) == 1 and len(fetch.calls) == 2


async def test_bidcars_gives_up_after_attempts(monkeypatch):
    monkeypatch.setattr("app.providers.bidcars.asyncio.sleep", _no_sleep)
    fetch = fake_fetch([(403, LOT_URL, "")])
    with pytest.raises(ProviderError, match="blocked"):
        await BidCarsProvider(fetch=fetch, attempts=3).search(VIN)
    assert len(fetch.calls) == 3


async def _no_sleep(_seconds):
    return None


async def test_bidcars_merges_with_copart_source_via_aggregator():
    copart_lot = parse_bidcars_lot(bidcars_html(), "https://bid.cars/en/lot/1-63199206/x")
    fetch = fake_fetch([(200, "https://bid.cars/en/lot/1-63199206/x", bidcars_html())])

    from app.providers.base import Provider

    class CopartFake(Provider):
        name = "copart"

        async def search(self, vin):
            return [copart_lot]

    res = await search_all([CopartFake(), BidCarsProvider(fetch=fetch)], VIN, timeout_s=5)
    assert [x.key for x in res.lots] == ["copart:63199206"]  # same lot from 2 sources: once


def test_hibid_item_vin_from_title():
    lot = normalize_record("hibid", json.loads((FIX / "hibid_item.json").read_text()))
    assert lot.key == "hibid:331542767"  # global lotId, not the per-auction lot "1"
    assert lot.vin == "JM1CW2BL0C0141475"
    assert lot.year == 2012 and lot.model == "Mazda5 Wagon"
    assert lot.location == "Inverness, FL"
    assert lot.current_bid == 1500
    assert lot.sale_date.startswith("2026-12-01T07:30")
    assert lot.url == "https://hibid.com/lot/331542767"


def test_govdeals_item():
    item = json.loads((FIX / "govdeals_item.json").read_text())
    assert not any("contact" in k for k in item)  # personal data stripped from the fixture
    lot = normalize_record("govdeals", item)
    assert lot.key == "govdeals:726-2887"
    assert lot.vin == "1GTHG39RXW1011219"
    assert (lot.year, lot.make, lot.model) == (1998, "GMC", "Savana")
    assert lot.odometer == 15072
    assert lot.location == "Goodlettsville, TN"
    assert lot.sale_date.startswith("2026-12-01")
    assert lot.current_bid == 15300


URL = "https://api.apify.com/v2/acts/memo23~copart-scraper/run-sync-get-dataset-items"


@respx.mock
async def test_copart_template_sends_vin11_prefix():
    route = respx.post(URL).mock(return_value=httpx.Response(201, json=[]))
    s = Settings(_env_file=None, apify_token="t")
    copart = next(p for p in build_providers(s) if p.name == "copart")
    await copart.search(VIN)
    body = json.loads(route.calls.last.request.content)
    assert body == {"site": "us", "vin": "1FM5K8F85EG", "includeOffsiteLots": True, "maxItems": 10}


def test_registry_sources_and_toggles():
    names = [p.name for p in build_providers(Settings(_env_file=None, apify_token="t"))]
    expected = ["copart", "copart_ca", "hibid", "manheim", "govdeals", "bidcars"]
    assert names == [*expected, "publicsurplus"]
    no_key = [p.name for p in build_providers(Settings(_env_file=None))]
    assert no_key == ["bidcars", "publicsurplus"]  # free sources work without an Apify token
    custom = json.dumps(
        [
            {
                "name": "hibid",
                "actor_id": "a/b",
                "input_template": {"q": "{vin}"},
                "enabled": False,
            },
            {"name": "manheim", "actor_id": "x/y", "input_template": {"vins": ["{vin}"]}},
        ]
    )
    s = Settings(
        _env_file=None,
        apify_token="t",
        extra_apify_sources=custom,
        enable_bidcars=False,
        enable_iaai=True,
        enable_publicsurplus=False,
    )
    assert [p.name for p in build_providers(s)] == ["copart", "iaai", "manheim"]


def test_extra_sources_validation():
    with pytest.raises(ValueError):
        Settings(_env_file=None, extra_apify_sources="{not json")
    with pytest.raises(ValueError):
        Settings(_env_file=None, extra_apify_sources='[{"name": "x"}]')
    assert Settings(_env_file=None, extra_apify_sources="").extra_apify_sources == "[]"


async def test_keyword_search_skips_vin_only_sources():
    fetch = fake_fetch([(200, LOT_URL, bidcars_html())])
    kw = ApifyProvider("copart", "a/b", {}, "t", keyword_template={"q": "{query}"})
    no_kw = ApifyProvider("x", "a/b", {}, "t")
    assert kw.supports_keywords and not no_kw.supports_keywords
    with respx.mock:
        respx.post(url__startswith="https://api.apify.com/").mock(
            return_value=httpx.Response(201, json=[])
        )
        res = await search_keywords_all([kw, no_kw, BidCarsProvider(fetch=fetch)], "ford", 5)
    assert [s.source for s in res.sources] == ["copart"]
    assert fetch.calls == []


# --- verification of partial (masked) matches ------------------------------------

from app.aggregator import verify_partials  # noqa: E402
from app.alerts import format_alert  # noqa: E402
from app.models import Lot  # noqa: E402

TARGET = "1FM5K8F85EGB39580"


def _masked(lot_id):
    return Lot(source="copart", lot_id=lot_id, vin="1FM5K8F85EG******", vin_match="partial")


async def test_verify_partials_confirms_drops_and_keeps_unknown():
    full = {"1": TARGET, "2": "1FM5K8F85EGB99999", "3": None}

    async def verify(lot):
        if lot.lot_id == "4":
            raise RuntimeError("site down")
        return full.get(lot.lot_id)

    exact = Lot(source="hibid", lot_id="9", vin=TARGET, vin_match="exact")
    lots = [exact, _masked("1"), _masked("2"), _masked("3"), _masked("4")]
    out = await verify_partials(lots, TARGET, verify)
    by_id = {x.lot_id: x for x in out}
    assert set(by_id) == {"9", "1", "3", "4"}  # lot 2 is a different car: dropped
    assert by_id["1"].vin == TARGET and by_id["1"].vin_match == "exact"  # confirmed
    assert by_id["3"].vin_match == "partial" and by_id["4"].vin_match == "partial"


async def test_search_all_uses_bidcars_to_verify_and_fixes_counts():
    from app.providers.base import Provider

    class CopartFake(Provider):
        name = "copart"

        async def search(self, vin):
            return [_masked("1"), _masked("2")]

    class Verifier(BidCarsProvider):
        async def search(self, vin):
            return []

        async def full_vin_for(self, lot):
            return TARGET if lot.lot_id == "1" else "1FM5K8F85EGB99999"

    res = await search_all([CopartFake(), Verifier()], TARGET, timeout_s=5)
    assert [(x.key, x.vin_match) for x in res.lots] == [("copart:1", "exact")]
    assert {s.source: s.count for s in res.sources} == {"copart": 1, "bidcars": 0}


async def test_full_vin_for_uses_lot_page():
    fetch = fake_fetch([(200, "https://bid.cars/en/lot/0-45882107/x", bidcars_html())])
    p = BidCarsProvider(fetch=fetch)
    assert await p.full_vin_for(Lot(source="iaai", lot_id="45882107")) == TARGET
    assert fetch.calls == ["https://bid.cars/en/lot/0-45882107"]
    assert await p.full_vin_for(Lot(source="hibid", lot_id="1")) is None  # not on bid.cars
    gone = BidCarsProvider(fetch=fake_fetch([(410, "https://bid.cars/en/lot/1-5", "")]))
    assert await gone.full_vin_for(Lot(source="copart", lot_id="5")) is None


def test_alert_note_for_possible_matches():
    text = format_alert(TARGET, [Lot(source="iaai", lot_id="1", vin=TARGET)], note="Also 2 new")
    assert text.endswith("Also 2 new")


def test_manheim_public_lot():
    item = json.loads((FIX / "manheim_item.json").read_text())
    assert not {"sellerName", "sellerCity", "address"} & set(item)  # seller details stripped
    lot = normalize_record("manheim", item)
    assert lot.key == "manheim:Simulcast.BWAE.14105043"
    assert lot.vin == "2FMPK4K82HBC14612"
    assert (lot.year, lot.make, lot.model) == (2017, "Ford", "Edge Titanium")
    assert lot.odometer == 205162
    assert lot.title_type == "Title Present"
    assert lot.location == "Elkridge, MD"  # state parsed by the cost calculator
    assert lot.sale_date.startswith("2026-12-01")
    assert lot.url.startswith("https://publicauction.manheim.com/")


def test_manheim_not_found_row_is_skipped():
    miss = {"vin": VIN, "scrapedAt": "2026-12-01T06:11:09Z",
            "error": "No public auction lot found for this VIN."}  # fmt: skip
    assert normalize_record("manheim", miss) is None


@respx.mock
async def test_manheim_sends_vin_lookup():
    url = "https://api.apify.com/v2/acts/recordsdata~manheim-scraper/run-sync-get-dataset-items"
    route = respx.post(url).mock(return_value=httpx.Response(201, json=[]))
    s = Settings(_env_file=None, apify_token="t")
    manheim = next(p for p in build_providers(s) if p.name == "manheim")
    assert not manheim.supports_keywords  # VIN only: keeps saved-search costs down
    await manheim.search(VIN)
    assert json.loads(route.calls.last.request.content) == {
        "mode": "urls",
        "vins": [VIN],
        "maxItems": 3,
    }


async def test_per_source_time_limit():
    import asyncio as _asyncio

    from app.providers.base import Provider

    class Slow(Provider):
        name = "slow"
        max_seconds = 0.05

        async def search(self, vin):
            await _asyncio.sleep(1)
            return []

    class Fast(Provider):
        name = "fast"

        async def search(self, vin):
            await _asyncio.sleep(0.1)  # longer than Slow's own limit, within the search limit
            return []

    res = await search_all([Slow(), Fast()], VIN, timeout_s=5)
    st = {s.source: s for s in res.sources}
    assert not st["slow"].ok and st["slow"].error == "timed out after 0.05s"
    assert st["fast"].ok


def test_govdeals_has_30s_limit():
    s = Settings(_env_file=None, apify_token="t")
    by_name = {p.name: p for p in build_providers(s)}
    assert by_name["govdeals"].timeout_s == 30 and by_name["govdeals"].max_seconds == 40
    assert by_name["hibid"].timeout_s == s.apify_timeout_s  # others keep the default


def test_scrapling_logging_is_quieted():
    import logging

    from app.providers.bidcars import _quiet_scrapling

    lg = logging.getLogger("scrapling")
    lg.addHandler(logging.StreamHandler())
    lg.setLevel(logging.INFO)
    _quiet_scrapling()
    assert lg.level == logging.WARNING and lg.handlers == [] and lg.propagate
