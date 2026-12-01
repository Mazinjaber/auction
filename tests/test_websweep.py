"""Web-wide VIN search: search API discovery + Scrapling page verification."""

import json

import httpx
import respx

from app.aggregator import search_all
from app.config import Settings
from app.models import Lot
from app.providers.websweep import (
    WebSweepProvider,
    brave_search,
    firecrawl_search,
    is_covered,
    is_public_url,
    parse_web_page,
)
from app.registry import build_providers

VIN = "1FM5K8F85EGB39580"
PAGE = f"""<html><head><title>2014 Ford Explorer Limited for sale</title>
<meta property="og:image" content="https://img.example.com/car.jpg">
<script type="application/ld+json">{{"@type": "Car", "brand": {{"@type": "Brand", "name": "Ford"}},
"model": "Explorer", "vehicleModelDate": "2014",
"mileageFromOdometer": {{"value": "178,749", "unitCode": "SMI"}},
"offers": {{"@type": "Offer", "price": "6500"}}}}</script></head>
<body><p>VIN: {VIN}</p></body></html>"""


def test_url_guards():
    assert is_public_url("https://dealer.example.com/car/1")
    for bad in (
        "http://localhost/x",
        "https://127.0.0.1/x",
        "https://10.0.0.1/x",
        "ftp://example.com/x",
        "https://intranet.internal/x",
        "https://nohost/",
    ):
        assert not is_public_url(bad), bad
    assert is_covered("https://www.copart.com/lot/1") and is_covered("https://bid.cars/en/lot/1")
    assert not is_covered("https://autoastat.com/x")


def test_parse_web_page():
    lot = parse_web_page(PAGE, "https://www.dealer.example.com/car/1", VIN)
    assert lot.source == "dealer.example.com" and lot.vin_match == "web"
    assert (lot.year, lot.make, lot.model) == (2014, "Ford", "Explorer")
    assert lot.odometer == 178749 and lot.current_bid == 6500
    assert lot.image_url == "https://img.example.com/car.jpg"
    plain = parse_web_page(f"<title>1999 Jeep history report</title><p>{VIN}</p>",
                           "https://history.example.org/v", VIN)  # fmt: skip
    assert plain.year == 1999 and plain.model == "1999 Jeep history report"


def make_provider(results, pages, **kw):
    fetched = []

    async def search(query, limit):
        assert query == f'"{VIN}"'
        return results

    async def fetch(url, timeout_s):
        fetched.append(url)
        return pages.get(url, (404, url, ""))

    p = WebSweepProvider("firecrawl", "k", search=search, fetch=fetch, **kw)
    p.fetched = fetched
    return p


async def test_sweep_verifies_pages_and_skips_covered_and_private():
    results = [
        {"url": "https://www.copart.com/lot/1", "title": "", "snippet": VIN},  # covered
        {"url": "http://127.0.0.1/admin", "title": "", "snippet": VIN},  # private
        {"url": "https://a.example.com/car", "title": "car", "snippet": ""},  # verified on page
        {"url": "https://b.example.com/x", "title": "nope", "snippet": ""},  # VIN not on page
        {"url": "https://c.example.com/blocked", "title": f"Report {VIN}", "snippet": ""},
        {"url": "https://a.example.com/car#photos", "title": "dup", "snippet": ""},  # duplicate
    ]
    pages = {
        "https://a.example.com/car": (200, "https://a.example.com/car", PAGE),
        "https://b.example.com/x": (200, "https://b.example.com/x", "<p>other car</p>"),
        "https://c.example.com/blocked": (403, "https://c.example.com/blocked", ""),
    }
    p = make_provider(results, pages)
    lots = await p.search(VIN)
    by_site = {lot.source: lot for lot in lots}
    assert set(by_site) == {"a.example.com", "c.example.com"}
    assert by_site["a.example.com"].raw["verified"] is True
    assert by_site["c.example.com"].raw["verified"] is False  # search engine saw it; we couldn't
    assert sorted(p.fetched) == sorted(pages)  # covered/private/duplicate never fetched


async def test_sweep_respects_max_pages():
    results = [{"url": f"https://s{i}.example.com/", "title": "", "snippet": ""} for i in range(20)]
    p = make_provider(results, {}, max_pages=3)
    await p.search(VIN)
    assert len(p.fetched) == 3


async def test_web_mentions_stay_labeled_in_aggregator():
    url = "https://a.example.com/car"
    p = make_provider([{"url": url, "title": "", "snippet": ""}], {url: (200, url, PAGE)})
    res = await search_all([p], VIN, timeout_s=5)
    assert [(lot.source, lot.vin_match) for lot in res.lots] == [("a.example.com", "web")]


@respx.mock
async def test_firecrawl_and_brave_backends():
    respx.post("https://api.firecrawl.dev/v2/search").mock(return_value=httpx.Response(200, json={
        "success": True, "data": {"web": [{"url": "https://x.com/1", "title": "T",
                                           "description": f"VIN {VIN}"}]}}))  # fmt: skip
    respx.get("https://api.search.brave.com/res/v1/web/search").mock(
        return_value=httpx.Response(200, json={"web": {"results": [
            {"url": "https://y.com/2", "title": "U", "description": "d"}]}}))  # fmt: skip
    async with httpx.AsyncClient() as c:
        fc = await firecrawl_search(c, "fc-key", f'"{VIN}"', 10)
        br = await brave_search(c, "br-key", f'"{VIN}"', 10)
    assert fc == [{"url": "https://x.com/1", "title": "T", "snippet": f"VIN {VIN}"}]
    assert br == [{"url": "https://y.com/2", "title": "U", "snippet": "d"}]
    req = respx.calls[0].request
    assert req.headers["Authorization"] == "Bearer fc-key"
    assert json.loads(req.content) == {"query": f'"{VIN}"', "limit": 10}
    assert respx.calls[1].request.headers["X-Subscription-Token"] == "br-key"


def test_registry_adds_web_source_only_with_key():
    off = Settings(_env_file=None, enable_bidcars=False, enable_publicsurplus=False)
    assert "web" not in [p.name for p in build_providers(off)]
    on = Settings(
        _env_file=None, enable_bidcars=False, enable_publicsurplus=False, web_search_api_key="fc-x"
    )
    assert [p.name for p in build_providers(on)] == ["web"]


def test_watch_alert_ignores_web_mentions(client, http_mock, monkeypatch):
    from app.providers.mock import MockProvider
    from tests.conftest import DEMO_VIN, WEBHOOK

    async def web_only(self, vin):
        return [Lot(source="example.com", lot_id="w1", vin=vin, vin_match="web")]

    monkeypatch.setattr(MockProvider, "search", web_only)
    client.patch("/api/me", json={"alert_webhook_url": WEBHOOK})
    client.post("/api/watchlist", json={"vin": DEMO_VIN})
    client.post("/api/watchlist/check")
    assert http_mock["webhook"].call_count == 0
    report = client.get(f"/api/vin/{DEMO_VIN}/report").json()
    assert report["appearances"] == 0 and report["web_mentions"][0]["site"] == "example.com"


@respx.mock
async def test_search_retries_once_on_server_error(monkeypatch):
    async def no_sleep(_s):
        return None

    monkeypatch.setattr("app.providers.websweep.asyncio.sleep", no_sleep)
    ok = httpx.Response(200, json={"success": True, "data": {"web": []}})
    route = respx.post("https://api.firecrawl.dev/v2/search").mock(
        side_effect=[httpx.Response(502), ok]
    )
    p = WebSweepProvider("firecrawl", "k")
    assert await p.search(VIN) == [] and route.call_count == 2
    await p.aclose()
