"""ALLOWED_STATES: Texas-only searches."""

import json

import respx

from app.aggregator import filter_region, search_all
from app.config import Settings
from app.costs import mentions_state
from app.models import Lot, SearchResult, SourceStatus
from app.providers.base import Provider
from app.registry import build_providers

VIN = "1FM5K8F85EGB39580"
TX = frozenset({"TX"})


def lot(source, lot_id, location, match="exact", **raw):
    return Lot(source=source, lot_id=lot_id, vin=VIN, location=location, vin_match=match,
               raw=raw)  # fmt: skip


def test_filter_region_keeps_only_texas():
    lots = [
        lot("copart", "1", "TX - HOUSTON"),
        lot("copart", "2", "MN - MINNEAPOLIS NORTH"),
        lot("iaai", "3", "Providence (RI)", via="bid.cars"),
        lot("hibid", "4", "Sarita, TX"),
        lot("govdeals", "5", "Lakeville, MN"),
        lot("publicsurplus", "6", "City of Houston - Asset Disposition Warehouse, TX"),
        lot("copart", "7", "COPART NETWORK"),  # unknown location: kept
        lot(
            "machinio.mx", "8", None, match="web", page_title="1998 GMC Savana, Goodlettsville, TN"
        ),
        lot("dealer.com", "9", None, match="web", snippet="Clean title, located in Dallas, Texas"),
    ]
    statuses = [SourceStatus("copart", True, 3), SourceStatus("bidcars", True, 1),
                SourceStatus("hibid", True, 1), SourceStatus("govdeals", True, 1)]  # fmt: skip
    res = filter_region(SearchResult(VIN, lots, statuses), TX)
    assert [x.lot_id for x in res.lots] == ["1", "4", "6", "7", "9"]
    assert {s.source: s.count for s in res.sources} == {
        "copart": 2,
        "bidcars": 0,
        "hibid": 1,
        "govdeals": 0,
    }


def test_no_region_means_everything():
    res = SearchResult(VIN, [lot("copart", "2", "MN - X")], [])
    assert len(filter_region(res, frozenset()).lots) == 1


def test_mentions_state():
    assert mentions_state("Located in Houston, Texas", TX)
    assert mentions_state("Auction in Austin, TX 78744", TX)
    assert mentions_state("Yard: Dallas (TX)", TX)
    assert not mentions_state("Goodlettsville, TN", TX)
    assert not mentions_state("TXT file, DXTX model", TX)


async def test_search_all_applies_region():
    class Src(Provider):
        name = "copart"

        async def search(self, vin):
            return [lot("copart", "1", "TX - DALLAS", match=None),
                    lot("copart", "2", "CA - SACRAMENTO", match=None)]  # fmt: skip

    res = await search_all([Src()], VIN, timeout_s=5, states=TX)
    assert [x.lot_id for x in res.lots] == ["1"] and res.sources[0].count == 1


@respx.mock
async def test_registry_narrows_sources_to_texas():
    s = Settings(_env_file=None, apify_token="t", allowed_states="tx", enable_bidcars=False,
                 enable_publicsurplus=False)  # fmt: skip
    by_name = {p.name: p for p in build_providers(s)}
    assert "copart_ca" not in by_name  # Canada skipped
    assert by_name["copart"].input_template["locationStates"] == ["TX"]
    assert by_name["hibid"].input_template["state"] == "TX"
    assert "states" not in json.dumps(by_name["manheim"].input_template)
    two = Settings(_env_file=None, apify_token="t", allowed_states="TX,OK")
    hibid = next(p for p in build_providers(two) if p.name == "hibid")
    assert "state" not in hibid.input_template  # HiBid takes one state only
    everywhere = {p.name for p in build_providers(Settings(_env_file=None, apify_token="t"))}
    assert "copart_ca" in everywhere


def test_me_reports_region(make_client, settings):
    from tests.conftest import signup

    c = make_client(settings.model_copy(update={"allowed_states": "TX"}))
    c.headers.update(signup(c))
    assert c.get("/api/me").json()["allowed_states"] == ["TX"]


def test_region_applied_to_api_search(make_client, settings, monkeypatch):
    from app.providers.mock import MockProvider
    from tests.conftest import DEMO_VIN, signup

    async def two_states(self, vin):
        return [Lot(source="mock", lot_id="tx", vin=vin, location="TX - HOUSTON"),
                Lot(source="mock", lot_id="ca", vin=vin, location="CA - FRESNO")]  # fmt: skip

    monkeypatch.setattr(MockProvider, "search", two_states)
    c = make_client(settings.model_copy(update={"allowed_states": "TX"}))
    c.headers.update(signup(c))
    body = c.get("/api/search", params={"vin": DEMO_VIN}).json()
    assert [x["lot_id"] for x in body["lots"]] == ["tx"]


def test_dropped_web_mentions_reduce_the_web_count():
    lots = [lot("machinio.mx", "8", None, match="web", page_title="Goodlettsville, TN"),
            lot("x.com", "9", None, match="web", snippet="Houston, Texas")]  # fmt: skip
    res = filter_region(SearchResult(VIN, lots, [SourceStatus("web", True, 2)]), TX)
    assert [x.lot_id for x in res.lots] == ["9"] and res.sources[0].count == 1


def test_big_page_is_parsed_without_a_dom_tree():
    from app.providers.websweep import parse_web_page

    big = "<html><head><title>2014 Ford Explorer</title></head><body>" + "x" * 1_400_000
    lot = parse_web_page(big + VIN + "</body></html>", "https://a.example.com/c", VIN)
    assert lot.year == 2014 and lot.model == "2014 Ford Explorer"
