from app.providers.mock import MockProvider
from tests.conftest import DEMO_VIN, WEBHOOK, signup


def test_health(client):
    r = client.get("/health")
    assert r.json() == {"ok": True, "db": "ok", "sources": ["mock"]}
    assert r.headers.get("X-Request-ID")


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Auction VIN Finder" in r.text


def test_search_happy_path(client):
    r = client.get("/api/search", params={"vin": " 1hgcm8-2633a004352 "})
    assert r.status_code == 200
    body = r.json()
    assert body["vin"] == DEMO_VIN
    assert body["found"] == 1
    assert body["lots"][0]["make"] == "HONDA"
    assert body["sources"] == [
        {
            "source": "mock",
            "ok": True,
            "count": 1,
            "seconds": body["sources"][0]["seconds"],
            "error": None,
        }
    ]
    assert body["vehicle"]["make"] == "HONDA" and body["vehicle"]["year"] == 2003
    assert body["vin_warning"] is None
    assert [h["key"] for h in body["history"]] == ["mock:DEMO-12345678"]
    assert body["new_lot_keys"] == ["mock:DEMO-12345678"]
    assert body["cached"] is False


def test_search_invalid_vin_422(client):
    r = client.get("/api/search", params={"vin": "ABC"})
    assert r.status_code == 422 and "17" in r.json()["detail"]
    r = client.get("/api/search", params={"vin": "1HGCM82633A00435O"})
    assert r.status_code == 422


def test_search_check_digit_warning(client):
    body = client.get("/api/search", params={"vin": "1HGCM82643A004352"}).json()
    assert "Check digit" in body["vin_warning"] and body["found"] == 0


def test_cache_hit_on_second_call(client, monkeypatch):
    calls = {"n": 0}
    original = MockProvider.search

    async def counting(self, vin):
        calls["n"] += 1
        return await original(self, vin)

    monkeypatch.setattr(MockProvider, "search", counting)
    first = client.get("/api/search", params={"vin": DEMO_VIN}).json()
    second = client.get("/api/search", params={"vin": DEMO_VIN}).json()
    assert first["cached"] is False and second["cached"] is True
    assert second["lots"] == first["lots"] and "cached_at" in second
    assert calls["n"] == 1
    fresh = client.get("/api/search", params={"vin": DEMO_VIN, "fresh": "true"}).json()
    assert fresh["cached"] is False and calls["n"] == 2
    assert fresh["new_lot_keys"] == []  # already seen


def test_failed_source_is_not_cached(make_client, settings, monkeypatch):
    async def boom(self, vin):
        raise RuntimeError("down")

    monkeypatch.setattr(MockProvider, "search", boom)
    c = make_client(settings)
    c.headers.update(signup(c))
    first = c.get("/api/search", params={"vin": DEMO_VIN}).json()
    assert first["sources"][0]["ok"] is False and first["found"] == 0
    assert c.get("/api/search", params={"vin": DEMO_VIN}).json()["cached"] is False


def test_watchlist_crud(client):
    assert client.get("/api/watchlist").json() == []
    r = client.post("/api/watchlist", json={"vin": DEMO_VIN.lower(), "note": "blue accord"})
    assert (
        r.status_code == 201 and r.json()["vin"] == DEMO_VIN and r.json()["note"] == "blue accord"
    )
    assert client.post("/api/watchlist", json={"vin": DEMO_VIN}).status_code == 409
    assert client.post("/api/watchlist", json={"vin": "bad"}).status_code == 422
    items = client.get("/api/watchlist").json()
    assert [w["vin"] for w in items] == [DEMO_VIN] and items[0]["last_checked_at"] is None
    assert client.delete(f"/api/watchlist/{DEMO_VIN}").status_code == 204
    assert client.delete(f"/api/watchlist/{DEMO_VIN}").status_code == 404
    assert client.get("/api/watchlist").json() == []


def test_check_now_creates_sighting_and_alerts_once(client, http_mock):
    r = client.patch("/api/me", json={"alert_webhook_url": WEBHOOK})
    assert r.status_code == 200 and r.json()["alert_webhook_url"] == WEBHOOK
    client.post("/api/watchlist", json={"vin": DEMO_VIN})
    r = client.post("/api/watchlist/check")
    assert r.json() == {"new_lots_per_vin": {DEMO_VIN: 1}}
    assert http_mock["webhook"].call_count == 1
    payload = http_mock["webhook"].calls.last.request.content.decode()
    assert "DEMO-12345678" in payload and "content" in payload and "text" in payload

    # history now has the sighting, and a second check finds nothing new -> no 2nd alert
    assert client.post("/api/watchlist/check").json() == {"new_lots_per_vin": {DEMO_VIN: 0}}
    assert http_mock["webhook"].call_count == 1
    assert client.get("/api/watchlist").json()[0]["last_checked_at"] is not None
    hist = client.get("/api/search", params={"vin": DEMO_VIN}).json()["history"]
    assert len(hist) == 1 and hist[0]["first_seen"]


def test_api_key_is_admin_override(make_client, settings):
    c = make_client(settings.model_copy(update={"api_key": "s3cret"}))
    assert c.get("/api/watchlist").status_code == 401  # login required
    assert c.get("/api/watchlist", headers={"X-API-Key": "wrong"}).status_code == 401
    r = c.get("/api/me", headers={"X-API-Key": "s3cret"})
    assert r.status_code == 200 and r.json()["user"]["is_admin"] is True
    assert c.get("/api/search", params={"vin": DEMO_VIN}).status_code == 401
    assert c.get("/health").status_code == 200  # health stays public
    assert c.get("/").status_code == 200


def test_api_key_ignored_when_not_configured(anon_client):
    assert anon_client.get("/api/me", headers={"X-API-Key": ""}).status_code == 401


def test_watch_alerts_only_on_exact_matches(client, http_mock, monkeypatch):
    from app.models import Lot

    async def masked_only(self, vin):
        return [Lot(source="mock", lot_id="P1", vin=vin[:11] + "******")]

    monkeypatch.setattr(MockProvider, "search", masked_only)
    client.patch("/api/me", json={"alert_webhook_url": WEBHOOK})
    client.post("/api/watchlist", json={"vin": DEMO_VIN})
    assert client.post("/api/watchlist/check").json() == {"new_lots_per_vin": {DEMO_VIN: 0}}
    assert http_mock["webhook"].call_count == 0  # possible match only: no alert, not counted


def test_watchlist_summary_shows_car_auction_and_sale(client):
    client.post("/api/watchlist", json={"vin": DEMO_VIN})
    assert client.get("/api/watchlist").json()[0]["summary"] is None  # not searched yet
    assert client.get("/api/search", params={"vin": DEMO_VIN}).status_code == 200
    s = client.get("/api/watchlist").json()[0]["summary"]
    assert s["title"] == "2003 HONDA ACCORD EX" and s["active"] == 1
    assert s["auctions"] == ["mock"] and s["locations"] == ["TX - HOUSTON"]
    assert s["top_bid"] == 1250.0 and s["next_sale"] and s["times_seen"] == 1
    # another user watching the same VIN never sees this user's sightings
    other = signup(client, email="other@example.com")
    assert client.post("/api/watchlist", json={"vin": DEMO_VIN}, headers=other).status_code == 201
    assert client.get("/api/watchlist", headers=other).json()[0]["summary"] is None
