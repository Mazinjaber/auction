import json

import httpx
import pytest
import respx

from app.config import Settings
from app.providers.apify import ApifyProvider, fill_template
from app.providers.base import ProviderError
from app.providers.mock import DEMO_VIN, MockProvider
from app.registry import build_providers

ACTOR = "spry_frame/iaai-copart-vehicle-auction-scraper"
URL = "https://api.apify.com/v2/acts/spry_frame~iaai-copart-vehicle-auction-scraper/run-sync-get-dataset-items"


def test_fill_template_recursive():
    tpl = {"a": ["{vin}", {"b": "x-{vin}"}], "n": 20, "t": True}
    assert fill_template(tpl, {"vin": "V"}) == {"a": ["V", {"b": "x-V"}], "n": 20, "t": True}
    assert fill_template({"q": ["{query}"]}, {"query": "honda accord"}) == {"q": ["honda accord"]}


@respx.mock
async def test_apify_provider_success():
    route = respx.post(URL).mock(
        return_value=httpx.Response(
            201,
            json=[
                {"lotNumber": "111", "vin": DEMO_VIN, "make": "HONDA"},
                {"noId": True},
            ],
        )
    )
    p = ApifyProvider("copart", ACTOR, '{"copartKeywords": ["{vin}"], "maxItems": 20}', "tok", 60)
    lots = await p.search(DEMO_VIN)
    await p.aclose()

    assert [lot.key for lot in lots] == ["copart:111"]
    req = route.calls.last.request
    assert json.loads(req.content) == {"copartKeywords": [DEMO_VIN], "maxItems": 20}
    assert req.url.params["timeout"] == "60"
    assert "token" not in req.url.params  # token must not be in the URL
    assert req.headers["Authorization"] == "Bearer tok"


@respx.mock
async def test_apify_provider_source_field():
    respx.post(URL).mock(
        return_value=httpx.Response(201, json=[{"lotNumber": "9", "vin": DEMO_VIN, "site": "IAAI"}])
    )
    p = ApifyProvider("iaai", ACTOR, {"keywords": ["{vin}"]}, "tok", source_field="site")
    lots = await p.search(DEMO_VIN)
    assert lots[0].source == "iaai"
    assert lots[0].vin_match is None  # set by the aggregator, not the provider


@respx.mock
async def test_apify_provider_http_error_hides_token():
    respx.post(URL).mock(
        return_value=httpx.Response(401, json={"error": {"message": "User was not found"}})
    )
    p = ApifyProvider("copart", ACTOR, {}, "secret-token")
    with pytest.raises(ProviderError) as exc:
        await p.search(DEMO_VIN)
    assert "401" in str(exc.value) and "secret-token" not in str(exc.value)


@respx.mock
async def test_apify_provider_bad_shape():
    respx.post(URL).mock(return_value=httpx.Response(201, json={"not": "a list"}))
    with pytest.raises(ProviderError):
        await ApifyProvider("copart", ACTOR, {}, "t").search(DEMO_VIN)


@respx.mock
async def test_apify_provider_network_error():
    respx.post(URL).mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(ProviderError, match="network error"):
        await ApifyProvider("copart", ACTOR, {}, "t").search(DEMO_VIN)


async def test_mock_provider():
    lots = await MockProvider().search(DEMO_VIN)
    assert len(lots) == 1 and lots[0].make == "HONDA" and lots[0].location == "TX - HOUSTON"
    assert await MockProvider().search("11111111111111111") == []


def test_registry():
    base = {"_env_file": None, "enable_bidcars": False, "extra_apify_sources": "[]",
            "enable_publicsurplus": False}  # fmt: skip
    assert build_providers(Settings(**base)) == []
    names = [p.name for p in build_providers(Settings(**base, apify_token="t", enable_iaai=True))]
    assert names == ["copart", "iaai"]
    s = Settings(**base, apify_token="t", enable_iaai=False, enable_mock_provider=True)
    assert [p.name for p in build_providers(s)] == ["copart", "mock"]
    mock_only = Settings(**base, enable_mock_provider=True)
    assert [p.name for p in build_providers(mock_only)] == ["mock"]


def test_settings_reject_bad_json_template():
    with pytest.raises(ValueError):
        Settings(_env_file=None, copart_input_template="{not json")


@respx.mock
async def test_apify_keyword_search_uses_keyword_template():
    route = respx.post(URL).mock(return_value=httpx.Response(201, json=[{"lotNumber": "5"}]))
    p = ApifyProvider(
        "copart",
        ACTOR,
        {"copartKeywords": ["{vin}"]},
        "t",
        keyword_template='{"copartKeywords": ["{query}"], "maxItems": 20}',
    )
    lots = await p.search_keywords("2018 honda accord")
    assert [lot.lot_id for lot in lots] == ["5"]
    assert json.loads(route.calls.last.request.content) == {
        "copartKeywords": ["2018 honda accord"],
        "maxItems": 20,
    }


async def test_keyword_search_unsupported_without_template():
    with pytest.raises(ProviderError):
        await ApifyProvider("copart", ACTOR, {}, "t").search_keywords("x")
