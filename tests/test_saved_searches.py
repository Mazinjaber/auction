from sqlalchemy import update

from app.db import SavedSearch, User
from app.models import Lot
from app.saved_searches import build_query, lot_matches
from tests.conftest import WEBHOOK


def ss(**kw):
    return SavedSearch(
        **{
            "make": "Honda",
            "model": None,
            "year_min": None,
            "year_max": None,
            "max_bid": None,
            **kw,
        }
    )


def lot(**kw):
    return Lot(
        source="copart",
        lot_id="1",
        **{"year": 2003, "make": "HONDA", "model": "ACCORD EX", "current_bid": 1250.0, **kw},
    )


def test_build_query():
    assert build_query(ss(model="Accord")) == "honda accord"
    assert build_query(ss(model="Accord", year_min=2018, year_max=2018)) == "2018 honda accord"
    assert build_query(ss(year_min=2015, year_max=2020)) == "honda"


def test_lot_matches():
    assert lot_matches(ss(), lot())
    assert lot_matches(ss(model="accord", year_min=2000, year_max=2005, max_bid=2000), lot())
    assert not lot_matches(ss(model="civic"), lot())
    assert not lot_matches(ss(year_min=2004), lot())
    assert not lot_matches(ss(year_max=2002), lot())
    assert not lot_matches(ss(year_min=2000), lot(year=None))
    assert not lot_matches(ss(max_bid=1000), lot())
    assert not lot_matches(ss(make="Toyota"), lot())


def test_saved_search_flow_baseline_then_alert(client, http_mock):
    with client.app.state.session_factory() as s:
        s.execute(update(User).values(plan="pro"))
        s.commit()
    client.patch("/api/me", json={"alert_webhook_url": WEBHOOK})
    bad = client.post(
        "/api/saved-searches", json={"make": "Honda", "year_min": 2010, "year_max": 2000}
    )
    assert bad.status_code == 422
    r = client.post(
        "/api/saved-searches",
        json={
            "make": "Honda",
            "model": "Accord",
            "year_min": 2000,
            "year_max": 2005,
            "max_bid": 5000,
        },
    )
    assert r.status_code == 201
    sid = r.json()["id"]
    assert [x["id"] for x in client.get("/api/saved-searches").json()] == [sid]

    first = client.post(f"/api/saved-searches/{sid}/run").json()
    assert first["baseline"] is True and len(first["matches"]) == 1 and first["new"] == 1
    assert http_mock["webhook"].call_count == 0  # baseline run never alerts

    second = client.post(f"/api/saved-searches/{sid}/run").json()
    assert second["new"] == 0 and http_mock["webhook"].call_count == 0

    # forget the hits -> the lot looks new -> one alert
    from app.db import SavedSearchHit

    with client.app.state.session_factory() as s:
        s.query(SavedSearchHit).delete()
        s.commit()
    third = client.post(f"/api/saved-searches/{sid}/run").json()
    assert third["new"] == 1 and http_mock["webhook"].call_count == 1
    assert "saved search" in http_mock["webhook"].calls.last.request.content.decode()

    assert client.delete(f"/api/saved-searches/{sid}").status_code == 204
    assert client.delete(f"/api/saved-searches/{sid}").status_code == 404
    assert client.post(f"/api/saved-searches/{sid}/run").status_code == 404
