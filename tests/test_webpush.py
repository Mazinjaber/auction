"""Built-in notifications (Web Push) + the fast watchlist check."""

import asyncio
import json

from sqlalchemy import select

from app.config import Settings
from app.db import PushSubscription
from app.models import Lot
from app.providers.base import Provider
from app.registry import build_providers
from tests.conftest import DEMO_VIN, signup

FCM = "https://fcm.googleapis.com/fcm/send/abc123def456ghi789"
KEYS = {"p256dh": "B" + "x" * 86, "auth": "y" * 22}


def test_public_key_is_created_once_and_kept(client):
    k1 = client.get("/api/push/key").json()["public_key"]
    k2 = client.get("/api/push/key").json()["public_key"]
    assert k1 == k2 and len(k1) > 80


def test_subscribe_only_real_push_services(client):
    for bad in (
        "http://fcm.googleapis.com/x/y/z/123456",
        "https://evil.example.com/push/123456",
        "https://169.254.169.254/latest/meta",
        "https://fcm.googleapis.com.evil.io/x1234",
    ):
        r = client.post("/api/push/subscribe", json={"endpoint": bad, "keys": KEYS})
        assert r.status_code == 422, bad
    for good in (FCM, "https://web.push.apple.com/QGuQyavXutnMGJ5Y5aqoQ",
                 "https://updates.push.services.mozilla.com/wpush/v2/gAAAAA",
                 "https://wns2-bl2p.notify.windows.com/w/?token=BQYAAAB"):  # fmt: skip
        body = {"endpoint": good, "keys": KEYS, "label": "Mac · Chrome"}
        assert client.post("/api/push/subscribe", json=body).status_code == 201
    assert len(client.get("/api/push/devices").json()) == 4


def test_devices_are_per_user(anon_client):
    a, b = signup(anon_client, "a@example.com"), signup(anon_client, "b@example.com")
    anon_client.post("/api/push/subscribe", json={"endpoint": FCM, "keys": KEYS}, headers=a)
    dev = anon_client.get("/api/push/devices", headers=a).json()[0]
    assert anon_client.get("/api/push/devices", headers=b).json() == []
    assert anon_client.delete(f"/api/push/devices/{dev['id']}", headers=b).status_code == 404
    # the same browser logging into account b moves the device to b
    anon_client.post("/api/push/subscribe", json={"endpoint": FCM, "keys": KEYS}, headers=b)
    assert anon_client.get("/api/push/devices", headers=a).json() == []
    assert len(anon_client.get("/api/push/devices", headers=b).json()) == 1
    r = anon_client.request("DELETE", "/api/push/subscribe", json={"endpoint": FCM}, headers=b)
    assert r.status_code == 204
    assert anon_client.get("/api/push/devices", headers=b).json() == []


def test_test_alert_reaches_device_and_dead_devices_are_removed(client, monkeypatch):
    sent = []

    def fake_send(sub, payload, pem, subject, ttl):
        sent.append((sub.endpoint, json.loads(payload), ttl))
        if "dead" in sub.endpoint:
            from pywebpush import WebPushException

            class R:
                status_code = 410

            raise WebPushException("gone", response=R())

    monkeypatch.setattr("app.webpush._send_one", fake_send)
    assert pem_is_pem(client)
    client.post("/api/push/subscribe", json={"endpoint": FCM, "keys": KEYS})
    client.post("/api/push/subscribe", json={"endpoint": FCM + "dead", "keys": KEYS})
    r = client.post("/api/me/test-alert").json()
    assert r["channels"] == {"device": True}
    payloads = [p for _, p, _ in sent]
    assert all(p["title"] == "🚨 New listing: 2003 HONDA ACCORD" for p in payloads)
    assert "TX - HOUSTON" in payloads[0]["body"] and payloads[0]["url"] and sent[0][2] == 86400
    endpoints = [d for d in client.app.state.session_factory().scalars(
        select(PushSubscription.endpoint))]  # fmt: skip
    assert endpoints == [FCM]  # the 410 device was cleaned up


def pem_is_pem(client):
    from app.webpush import vapid_keys

    with client.app.state.session_factory() as s:
        pem, pub = vapid_keys(s, client.app.state.settings)
    return pem.startswith("-----BEGIN PRIVATE KEY-----")


def test_static_pwa_files(client):
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert sw.headers["service-worker-allowed"] == "/" and "showNotification" in sw.text
    man = client.get("/manifest.webmanifest")
    assert man.json()["display"] == "standalone"
    icon = client.get("/icons/icon-192.png")
    assert icon.status_code == 200 and icon.content[:4] == b"\x89PNG"
    assert client.get("/icons/../main.py").status_code == 404


def test_fast_sources_flags():
    s = Settings(_env_file=None, apify_token="t", allowed_states="TX")
    fast = sorted(p.name for p in build_providers(s) if p.fast_ok)
    assert fast == ["bidcars", "manheim", "publicsurplus"]  # all $0 when nothing is new


def test_fast_check_uses_only_free_sources(client, monkeypatch):
    calls = []

    class Free(Provider):
        name, fast_ok = "free", True

        async def search(self, vin):
            calls.append(self.name)
            return [Lot(source="free", lot_id="1", vin=vin, location="TX - HOUSTON")]

    class Paid(Provider):
        name = "paid"

        async def search(self, vin):
            calls.append(self.name)
            return []

    from app.main import _scheduled_fast_watch

    client.post("/api/watchlist", json={"vin": DEMO_VIN})
    client.app.state.providers = [Free(), Paid()]
    asyncio.run(_scheduled_fast_watch(client.app))
    assert calls == ["free"]
    report = client.get(f"/api/vin/{DEMO_VIN}/report").json()
    assert report["appearances"] == 1  # the fast check recorded the new listing
