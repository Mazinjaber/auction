"""Public Surplus index: crawler, parser, storage and the index-backed source."""

import asyncio
from pathlib import Path

from sqlalchemy import select

from app.db import IndexedListing, make_engine, make_sessionmaker, run_migrations
from app.indexer import (
    PS_LOT,
    PS_SEARCH,
    IndexProvider,
    crawl_publicsurplus,
    listing_ids,
    parse_publicsurplus,
    store_index,
)
from app.models import Lot

FIX = Path(__file__).parent / "fixtures"
VIN = "1FMCU0F78EUC76783"


def lot_html():
    return (FIX / "publicsurplus_lot.html").read_text()


def test_parse_real_listing():
    lot = parse_publicsurplus(lot_html(), "4133687")
    assert lot.key == "publicsurplus:4133687" and lot.vin == VIN
    assert (lot.year, lot.make, lot.model) == (2014, "Ford", "Escape")
    assert lot.odometer == 90051 and lot.current_bid == 2600
    assert lot.sale_date == "2026-12-01T14:00:00-07:00"  # "Dec 1, 2026 02:00 PM MST"
    assert lot.location.endswith(", TX") and "Attorney General" in lot.location
    assert lot.url == PS_LOT.format(auc="4133687")


def test_listing_without_vin_is_skipped():
    assert parse_publicsurplus("<p>Auction #1 - Office chairs Time Left: 1h</p>", "1") is None


def test_listing_ids_dedupe():
    assert listing_ids('<a href="view?auc=5">a</a><a href="view?auc=5&x=1">b</a> auc=7') == [
        "5",
        "7",
    ]


def fake_fetch(pages):
    calls = []

    async def fetch(url, timeout_s):
        calls.append(url)
        return 200, url, pages.get(url, "")

    fetch.calls = calls
    return fetch


async def _no_sleep(_s):
    return None


def test_crawl_walks_pages_until_empty(monkeypatch):
    monkeypatch.setattr("app.indexer.asyncio.sleep", _no_sleep)
    pages = {
        PS_SEARCH.format(state="tx", page=0): "auc=4133687 auc=111",
        PS_SEARCH.format(state="tx", page=1): "auc=4133687",  # nothing new -> stop
        PS_LOT.format(auc="4133687"): lot_html(),
        PS_LOT.format(auc="111"): "<p>Auction #111 - Desk Time Left: 2h</p>",  # no VIN
    }
    fetch = fake_fetch(pages)
    lots = asyncio.run(crawl_publicsurplus(["tx"], fetch=fetch))
    assert [lot.lot_id for lot in lots] == ["4133687"]
    assert PS_SEARCH.format(state="tx", page=2) not in fetch.calls


def test_store_and_search_index(tmp_path):
    url = f"sqlite:///{tmp_path}/idx.db"
    run_migrations(url)
    factory = make_sessionmaker(make_engine(url))
    a = Lot(source="publicsurplus", lot_id="1", vin=VIN, model="Escape")
    b = Lot(source="publicsurplus", lot_id="2", vin="11111111111111111")
    with factory() as s:
        assert store_index(s, "publicsurplus", [a, b]) == {"listings": 2, "new": 2, "ended": 0}
        assert store_index(s, "publicsurplus", [a]) == {"listings": 1, "new": 0, "ended": 1}
        assert store_index(s, "publicsurplus", []) == {"listings": 0, "new": 0, "ended": 0}
        active = {r.lot_id: r.active for r in s.scalars(select(IndexedListing))}
    assert active == {"1": True, "2": False}  # an empty crawl never wipes the index
    p = IndexProvider("publicsurplus")
    assert asyncio.run(p.search(VIN)) == []  # not wired to a database yet
    p.session_factory = factory
    assert [x.key for x in asyncio.run(p.search(VIN))] == ["publicsurplus:1"]
    assert asyncio.run(p.search("11111111111111111")) == []  # ended listing


def test_admin_index_routes(make_client, settings, monkeypatch):
    c = make_client(settings.model_copy(update={"api_key": "admin-key-for-tests"}))
    admin = {"X-API-Key": "admin-key-for-tests"}
    called = {}

    async def fake_run(app):
        called["yes"] = True
        return {"listings": 0}

    monkeypatch.setattr("app.main.run_publicsurplus_index", fake_run)
    assert c.post("/api/admin/index/publicsurplus", headers=admin).status_code == 202
    assert c.post("/api/admin/index/nope", headers=admin).status_code == 404
    assert c.get("/api/admin/index", headers=admin).json() == {}
    from tests.conftest import signup

    assert c.get("/api/admin/index", headers=signup(c)).status_code == 403


def test_fields_stop_at_next_label_in_any_order():
    html = ("<p>Auction #4120367 - Lot 5 - 2018 FORD E-450 Time Left: 3 hours</p><p>Description "
            "Year: 2018 Make: Ford Model: E-450-GLAVAL Mileage: 240,770 VIN: 1FDFE4FS1JDC16473 "
            "Running Condition: STARTS WITH A BOOST</p>")  # fmt: skip
    lot = parse_publicsurplus(html, "4120367")
    assert (lot.year, lot.make, lot.model, lot.odometer) == (2018, "Ford", "E-450-GLAVAL", 240770)
    assert lot.vin == "1FDFE4FS1JDC16473"


def _scheduled(tmp_path, make_client, settings, with_listing):
    url = f"sqlite:///{tmp_path}/sched.db"
    run_migrations(url)
    if with_listing:
        with make_sessionmaker(make_engine(url))() as s:
            store_index(s, "publicsurplus", [Lot(source="publicsurplus", lot_id="1", vin=VIN)])
    c = make_client(settings.model_copy(update={
        "database_url": url, "enable_scheduler": True, "enable_publicsurplus": True}))  # fmt: skip
    return {j.id: j.next_run_time for j in c.app.state.scheduler.get_jobs()}


def test_index_job_is_scheduled_not_paused(tmp_path, make_client, settings):
    jobs = _scheduled(tmp_path, make_client, settings, with_listing=True)
    assert jobs["index_publicsurplus"] is not None  # was None = paused (the bug)
    assert all(t is not None for t in jobs.values()), jobs


def test_empty_index_crawls_soon(tmp_path, make_client, settings):
    from datetime import UTC, datetime, timedelta

    jobs = _scheduled(tmp_path, make_client, settings, with_listing=False)
    assert jobs["index_publicsurplus"] - datetime.now(UTC) < timedelta(minutes=2)


def test_admin_jobs_view(tmp_path, make_client, settings):
    c = make_client(settings.model_copy(update={"api_key": "admin-key-for-tests"}))
    assert c.get("/api/admin/jobs", headers={"X-API-Key": "admin-key-for-tests"}).json() == {
        "scheduler": "off", "jobs": {}}  # fmt: skip
    url = f"sqlite:///{tmp_path}/jobs.db"
    upd = {"api_key": "admin-key-for-tests", "database_url": url, "enable_scheduler": True}
    c2 = make_client(settings.model_copy(update=upd))
    body = c2.get("/api/admin/jobs", headers={"X-API-Key": "admin-key-for-tests"}).json()
    assert body["scheduler"] == "running"
    assert set(body["jobs"]) == {"watchlist", "watchlist_fast", "saved_searches", "sale_reminders"}
    assert all(body["jobs"].values())
