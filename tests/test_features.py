"""VIN history report, cost calculator, bulk search, alert channels + sale reminders."""

import asyncio
import json
import time
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from app.costs import auction_fee, estimate, road_miles, state_from_location
from app.db import BulkJob, LotSighting, SaleReminder, User, WatchedVin, utcnow
from app.history import build_report, record_history
from app.models import Lot
from app.reminders import send_sale_reminders
from tests.conftest import DEMO_VIN, WEBHOOK, signup

NTFY = "https://ntfy.sh"


def set_plan(client, plan, email=None):
    with client.app.state.session_factory() as s:
        q = update(User).values(plan=plan)
        if email:
            q = q.where(User.email == email)
        s.execute(q)
        s.commit()


# --- 1. history report ----------------------------------------------------------------


def _lot(lot_id, bid, sale, source="copart", match="exact"):
    return Lot(source=source, lot_id=lot_id, vin=DEMO_VIN, current_bid=bid, sale_date=sale,
               location="TX - HOUSTON", vin_match=match)  # fmt: skip


def test_history_report_and_free_limit(client):
    with client.app.state.session_factory() as s:
        record_history(s, DEMO_VIN, [_lot(str(i), 1000 + i * 100, f"2026-0{i}-10") for i in
                                     range(1, 6)])  # fmt: skip
        record_history(s, DEMO_VIN, [_lot("1", 900, "2026-01-10")])  # lower bid later
        record_history(s, DEMO_VIN, [_lot("P", 50, None, match="partial")])
        full = build_report(s, DEMO_VIN)
    assert full["appearances"] == 5 and full["possible_matches"] == 1
    assert full["entries"][0]["sale_date"] == "2026-05-10"  # newest first
    one = next(e for e in full["entries"] if e["lot_id"] == "1")
    assert one["max_bid"] == 1100 and one["last_bid"] == 900  # keeps the highest bid
    assert full["price"] == {"lowest_bid": 1100, "highest_bid": 1500, "latest_bid": 1500}

    free = client.get(f"/api/vin/{DEMO_VIN}/report").json()
    assert len(free["entries"]) == 3 and free["hidden_entries"] == 2 and free["limited"]
    set_plan(client, "pro")
    pro = client.get(f"/api/vin/{DEMO_VIN}/report").json()
    assert len(pro["entries"]) == 5 and not pro["limited"]
    assert client.get("/api/vin/BAD/report").status_code == 422


def test_search_records_shared_history(client, anon_client):
    client.get("/api/search", params={"vin": DEMO_VIN})
    other = signup(anon_client, "other@example.com")  # a different user sees it too
    report = anon_client.get(f"/api/vin/{DEMO_VIN}/report", headers=other).json()
    assert report["appearances"] == 1 and report["auctions"] == ["mock"]


# --- 2. cost calculator --------------------------------------------------------------


def test_state_parsing_and_distance():
    assert state_from_location("TX - HOUSTON") == "TX"
    assert state_from_location("Providence (RI)") == "RI"
    assert state_from_location("Inverness, FL") == "FL"
    assert state_from_location("COPART NETWORK") is None
    assert 1300 < road_miles("TX", "CA") < 1700  # center to center x 1.2
    assert road_miles("TX", "TX") == 0


def test_auction_fee_tiers():
    assert auction_fee("copart", 50) == 25 + 140
    assert auction_fee("copart", 1250) == 400 + 140
    assert auction_fee("copart", 20000) == round(20000 * 0.075 + 140, 2)
    assert auction_fee("hibid", 5000) == 0  # premium-based auctions have no fee table


def test_estimate_breakdown_and_overrides():
    e = estimate(source="copart", bid=1250, location="TX - HOUSTON", to_state="CA")
    assert e["auction_fee"] == 540 and e["from_state"] == "TX" and e["transport"] > 0
    assert e["total"] == round(1250 + 540 + e["transport"], 2)
    h = estimate(source="hibid", bid=1000, location="Inverness, FL", to_state="FL",
                 tax_pct=10, transport_override=0)  # fmt: skip
    assert h["buyer_premium"] == 100 and h["tax"] == 110 and h["total"] == 1210
    custom = estimate(source="copart_ca", bid=1000, location=None, to_state=None,
                      auction_fee_override=123, buyer_premium_pct=5)  # fmt: skip
    assert custom["auction_fee"] == 123 and custom["buyer_premium"] == 50


def test_estimate_endpoint(client):
    r = client.post(
        "/api/estimate",
        json={"source": "copart", "bid": 1250, "location": "TX - HOUSTON", "to_state": "ca"},
    )
    assert r.status_code == 200 and r.json()["to_state"] == "CA"
    assert (
        client.post(
            "/api/estimate", json={"source": "copart", "bid": 1, "to_state": "ZZ"}
        ).status_code
        == 422
    )
    assert "TX" in client.get("/api/estimate/config").json()["states"]


# --- 3. bulk search ------------------------------------------------------------------


def wait_for_job(client, job_id, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/bulk/{job_id}").json()
        if job["status"] in ("done", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError("bulk job did not finish")


def test_bulk_search_flow(client):
    assert client.post("/api/bulk", json={"vins": DEMO_VIN}).status_code == 402  # free plan
    set_plan(client, "pro")
    text = f"{DEMO_VIN}\n 11111111111111111, bad-vin ; {DEMO_VIN.lower()}"
    r = client.post("/api/bulk", json={"vins": text})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["total"] == 2 and body["invalid"] == ["bad-vin"]
    job = wait_for_job(client, body["id"])
    assert job["status"] == "done" and job["done"] == 2
    rows = {row["vin"]: row for row in job["rows"]}
    assert rows[DEMO_VIN]["status"] == "found" and rows[DEMO_VIN]["best"]["lot_id"]
    assert rows["11111111111111111"]["status"] == "not found"
    csv_text = client.get(f"/api/bulk/{body['id']}/csv").text
    assert csv_text.splitlines()[0].startswith("vin,status,exact_matches")
    assert DEMO_VIN in csv_text
    assert [j["id"] for j in client.get("/api/bulk").json()] == [body["id"]]


def test_bulk_limits_and_ownership(make_client, settings):
    c = make_client(settings.model_copy(update={"bulk_max_vins_pro": 1}))
    a, b = signup(c, "a@example.com"), signup(c, "b@example.com")
    set_plan(c, "pro")
    r = c.post("/api/bulk", json={"vins": [DEMO_VIN, "11111111111111111"]}, headers=a)
    assert r.status_code == 402 and "1 VINs" in r.json()["detail"]
    assert c.post("/api/bulk", json={"vins": "nothing valid"}, headers=a).status_code == 422
    job = c.post("/api/bulk", json={"vins": [DEMO_VIN]}, headers=a).json()
    assert c.get(f"/api/bulk/{job['id']}", headers=b).status_code == 404  # not yours


def test_interrupted_bulk_jobs_are_marked_failed(make_client, settings):
    c = make_client(settings)
    signup(c)
    with c.app.state.session_factory() as s:
        uid = s.scalar(select(User.id))
        s.add(BulkJob(user_id=uid, status="running", total=1, vins={"vins": [DEMO_VIN]}))
        s.commit()
    c2 = make_client(settings)  # simulates a restart (startup runs again)
    with c2.app.state.session_factory() as s:
        job = s.scalar(select(BulkJob))
        assert job.status == "failed" and "restart" in job.error


# --- 4. alert channels ---------------------------------------------------------------


def test_phone_and_reminder_settings(client):
    assert client.patch("/api/me/alerts", json={"phone": "555-1234"}).status_code == 422
    r = client.patch("/api/me/alerts", json={"phone": "+1 555-123-4567", "sale_reminders": False})
    assert r.json()["phone"] == "+15551234567" and r.json()["sale_reminders"] is False


def test_ntfy_push_and_test_alert(client, http_mock):
    assert client.post("/api/me/test-alert").status_code == 400  # nothing set up yet
    topic = client.post("/api/me/ntfy").json()["topic"]
    assert topic.startswith("avf-") and len(topic) > 20
    push = http_mock.post(f"{NTFY}/{topic}").mock(return_value=httpx.Response(200))
    client.patch("/api/me", json={"alert_webhook_url": WEBHOOK})
    r = client.post("/api/me/test-alert")
    assert r.json()["channels"] == {"webhook": True, "push": True}
    assert push.calls.last.request.headers["Title"].startswith("New auction listing")
    assert push.calls.last.request.headers["Priority"] == "urgent"
    assert "rotating_light" in push.calls.last.request.headers["Tags"]
    assert client.delete("/api/me/ntfy").status_code == 204


def test_sms_only_for_pro_with_twilio(make_client, settings, http_mock):
    cfg = settings.model_copy(update={"twilio_account_sid": "AC1", "twilio_auth_token": "tok",
                                      "twilio_from_number": "+15550000000"})  # fmt: skip
    c = make_client(cfg)
    c.headers.update(signup(c))
    sms = http_mock.post("https://api.twilio.com/2010-04-01/Accounts/AC1/Messages.json").mock(
        return_value=httpx.Response(201, json={"sid": "SM1"})
    )
    c.patch("/api/me/alerts", json={"phone": "+15551234567"})
    assert c.post("/api/me/test-alert").status_code == 400  # free plan: no SMS
    set_plan(c, "pro")
    assert c.post("/api/me/test-alert").json()["channels"] == {"sms": True}
    body = sms.calls.last.request.content.decode()
    assert "To=%2B15551234567" in body and len(body) < 700


def test_telegram_link_flow(make_client, settings, http_mock):
    assert (
        make_client(settings).post("/api/me/telegram/link", headers={"X-API-Key": "x"}).status_code
        == 401
    )
    cfg = settings.model_copy(update={"telegram_bot_token": "123:ABC",
                                      "telegram_bot_username": "AvfBot",
                                      "telegram_webhook_secret": "hook-secret"})  # fmt: skip
    c = make_client(cfg)
    c.headers.update(signup(c))
    tg = http_mock.post("https://api.telegram.org/bot123:ABC/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    url = c.post("/api/me/telegram/link").json()["url"]
    assert url.startswith("https://t.me/AvfBot?start=")
    code = url.split("start=")[1]
    update_msg = {"message": {"text": f"/start {code}", "chat": {"id": 4242}}}
    assert c.post("/api/telegram/webhook", json=update_msg).status_code == 401  # no secret
    r = c.post("/api/telegram/webhook", json=update_msg,
               headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"})  # fmt: skip
    assert r.status_code == 200
    assert c.get("/api/me").json()["user"]["telegram_connected"] is True
    assert json.loads(tg.calls.last.request.content)["chat_id"] == "4242"
    assert c.post("/api/me/test-alert").json()["channels"] == {"telegram": True}
    assert c.delete("/api/me/telegram").status_code == 204
    assert c.get("/api/me").json()["user"]["telegram_connected"] is False


# --- 4b. sale-soon reminders -------------------------------------------------------


def _add_sighting(client, sale_in_hours, lot_id="R1", match="exact"):
    with client.app.state.session_factory() as s:
        uid = s.scalar(select(User.id))
        sale = (utcnow() + timedelta(hours=sale_in_hours)).isoformat()
        lot = Lot(source="copart", lot_id=lot_id, vin=DEMO_VIN, year=2003, make="HONDA",
                  sale_date=sale, vin_match=match)  # fmt: skip
        s.add(LotSighting(user_id=uid, vin=DEMO_VIN, source="copart", lot_id=lot_id,
                          data=lot.to_dict()))  # fmt: skip
        s.commit()


def test_sale_reminders_sent_once(client, http_mock):
    topic = client.post("/api/me/ntfy").json()["topic"]
    push = http_mock.post(f"{NTFY}/{topic}").mock(return_value=httpx.Response(200))
    client.post("/api/watchlist", json={"vin": DEMO_VIN})
    _add_sighting(client, 3, "SOON")
    _add_sighting(client, 72, "LATER")  # outside the 24h window
    _add_sighting(client, 2, "MAYBE", match="partial")  # never remind possible matches
    app = client.app

    async def run():
        return await send_sale_reminders(app.state.settings, app.state.session_factory)

    first = asyncio.run(run())
    assert list(first.values()) == [1] and push.call_count == 1
    assert "sells within 24 hours" in push.calls.last.request.headers["Title"]
    assert asyncio.run(run()) == {} and push.call_count == 1  # not sent twice
    with app.state.session_factory() as s:
        assert [r.lot_id for r in s.scalars(select(SaleReminder))] == ["SOON"]


def test_sale_reminders_respect_opt_out_and_watchlist(client, http_mock):
    topic = client.post("/api/me/ntfy").json()["topic"]
    http_mock.post(f"{NTFY}/{topic}").mock(return_value=httpx.Response(200))
    _add_sighting(client, 3, "NOTWATCHED")  # not on the watchlist: no reminder
    app = client.app
    run = send_sale_reminders(app.state.settings, app.state.session_factory)
    assert asyncio.run(run) == {}
    client.post("/api/watchlist", json={"vin": DEMO_VIN})
    client.patch("/api/me/alerts", json={"sale_reminders": False})
    run = send_sale_reminders(app.state.settings, app.state.session_factory)
    assert asyncio.run(run) == {}
    with app.state.session_factory() as s:
        assert s.scalar(select(WatchedVin.vin)) == DEMO_VIN


@pytest.mark.parametrize("hours", [-1, 0])
def test_past_sales_not_reminded(client, http_mock, hours):
    topic = client.post("/api/me/ntfy").json()["topic"]
    http_mock.post(f"{NTFY}/{topic}").mock(return_value=httpx.Response(200))
    client.post("/api/watchlist", json={"vin": DEMO_VIN})
    _add_sighting(client, hours, "PAST")
    app = client.app
    assert asyncio.run(send_sale_reminders(app.state.settings, app.state.session_factory)) == {}


def test_cached_search_still_records_history(client):
    from app.db import VehicleHistory

    client.get("/api/search", params={"vin": DEMO_VIN})
    with client.app.state.session_factory() as s:  # simulate a cache made before history existed
        s.query(VehicleHistory).delete()
        s.commit()
    assert client.get("/api/search", params={"vin": DEMO_VIN}).json()["cached"] is True
    assert client.get(f"/api/vin/{DEMO_VIN}/report").json()["appearances"] == 1


def test_city_level_transport_inside_texas():
    from app.costs import city_from_location

    assert city_from_location("TX - HOUSTON EAST") == "Houston, TX"
    assert city_from_location("TX - NORTH AUSTIN") == "Austin, TX"
    assert city_from_location("El Paso Transportation Authority, TX") == "El Paso, TX"
    assert city_from_location("City of Houston - Asset Disposition Warehouse, TX") == "Houston, TX"
    assert city_from_location("Providence (RI)") is None
    e = estimate(source="copart", bid=1000, location="El Paso Transportation Authority, TX",
                 to_state=None, to_city="Houston, TX")  # fmt: skip
    assert e["from_city"] == "El Paso, TX" and e["to_city"] == "Houston, TX"
    assert 800 < e["transport_miles"] < 1000 and e["transport"] > 500  # ~750 mi by road
    same = estimate(source="copart", bid=1000, location="TX - HOUSTON", to_state=None,
                    to_city="Houston, TX")  # fmt: skip
    assert same["transport"] == 200  # local tow: minimum charge, never $0
    state_only = estimate(source="copart", bid=1000, location="Inverness, FL", to_state="FL")
    assert state_only["transport"] == 200  # unknown city in same state: minimum, not $0


def test_estimate_config_lists_region_cities(make_client, settings):
    c = make_client(settings.model_copy(update={"allowed_states": "TX"}))
    c.headers.update(signup(c))
    cfg = c.get("/api/estimate/config").json()
    assert "Houston, TX" in cfg["cities"] and cfg["states"] == ["TX"]
    body = {"source": "copart", "bid": 1000, "location": "TX - AMARILLO", "to_city": "Dallas, TX"}
    r = c.post("/api/estimate", json=body)
    assert r.json()["to_city"] == "Dallas, TX" and r.json()["transport_miles"] > 300
