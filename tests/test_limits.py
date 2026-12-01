from sqlalchemy import update

from app.db import User
from tests.conftest import DEMO_VIN

VINS = ["1HGCM82633A004352", "11111111111111111", "1M8GDM9AXKP042788", "2T1BURHE0JC034371"]


def set_plan(client, plan):
    with client.app.state.session_factory() as s:
        s.execute(update(User).values(plan=plan))
        s.commit()


def test_free_watch_limit_402_and_pro_unlimited(client):
    for vin in VINS[:3]:
        assert client.post("/api/watchlist", json={"vin": vin}).status_code == 201
    r = client.post("/api/watchlist", json={"vin": VINS[3]})
    assert r.status_code == 402 and "3 watched VINs" in r.json()["detail"]
    set_plan(client, "pro")
    assert client.post("/api/watchlist", json={"vin": VINS[3]}).status_code == 201


def test_free_daily_search_limit_429(make_client, settings):
    from tests.conftest import signup

    c = make_client(settings.model_copy(update={"free_searches_per_day": 2, "cache_minutes": 0}))
    c.headers.update(signup(c))
    assert c.get("/api/search", params={"vin": DEMO_VIN}).status_code == 200
    assert c.get("/api/search", params={"vin": DEMO_VIN}).status_code == 200
    r = c.get("/api/search", params={"vin": DEMO_VIN})
    assert r.status_code == 429 and "2 searches per day" in r.json()["detail"]
    assert c.get("/api/me").json()["usage"]["searches_today"] == 2
    set_plan(c, "pro")
    assert c.get("/api/search", params={"vin": DEMO_VIN}).status_code == 200


def test_cached_searches_are_free(make_client, settings):
    from tests.conftest import signup

    c = make_client(settings.model_copy(update={"free_searches_per_day": 1}))
    c.headers.update(signup(c))
    assert c.get("/api/search", params={"vin": DEMO_VIN}).json()["cached"] is False
    for _ in range(3):
        r = c.get("/api/search", params={"vin": DEMO_VIN})
        assert r.status_code == 200 and r.json()["cached"] is True
    assert c.get("/api/search", params={"vin": DEMO_VIN, "fresh": "true"}).status_code == 429


def test_check_now_counts_each_vin_as_a_search(make_client, settings):
    from tests.conftest import signup

    c = make_client(settings.model_copy(update={"free_searches_per_day": 1}))
    c.headers.update(signup(c))
    c.post("/api/watchlist", json={"vin": VINS[0]})
    c.post("/api/watchlist", json={"vin": VINS[1]})
    assert c.post("/api/watchlist/check").status_code == 429


def test_saved_searches_are_pro_only(client):
    r = client.post("/api/saved-searches", json={"make": "Honda"})
    assert r.status_code == 402 and "Pro feature" in r.json()["detail"]
