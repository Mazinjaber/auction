import json
import time

import httpx
import pytest
from sqlalchemy import select

from app.billing import SignatureError, sign_payload, verify_signature
from app.db import User
from tests.conftest import signup

WHSEC = "whsec_test_secret"


@pytest.fixture
def bclient(make_client, settings):
    c = make_client(
        settings.model_copy(
            update={
                "stripe_secret_key": "sk_test_123",
                "stripe_webhook_secret": WHSEC,
                "stripe_price_id_pro": "price_pro",
            }
        )
    )
    c.headers.update(signup(c, "payer@example.com"))
    return c


def user(c):
    with c.app.state.session_factory() as s:
        return s.scalar(select(User).where(User.email == "payer@example.com"))


def post_event(c, event, secret=WHSEC, ts=None):
    body = json.dumps(event).encode()
    return c.post(
        "/api/billing/webhook",
        content=body,
        headers={
            "Stripe-Signature": sign_payload(body, secret, ts),
            "Content-Type": "application/json",
        },
    )


def test_verify_signature_unit():
    body = b'{"id": "evt_1"}'
    assert verify_signature(body, sign_payload(body, WHSEC), WHSEC) == {"id": "evt_1"}
    with pytest.raises(SignatureError):
        verify_signature(body, sign_payload(body, "other"), WHSEC)
    with pytest.raises(SignatureError):
        verify_signature(b'{"id": "evt_2"}', sign_payload(body, WHSEC), WHSEC)  # tampered
    with pytest.raises(SignatureError):
        verify_signature(body, sign_payload(body, WHSEC, int(time.time()) - 3600), WHSEC)
    with pytest.raises(SignatureError):
        verify_signature(body, None, WHSEC)


def test_webhook_rejects_bad_signature(bclient):
    assert post_event(bclient, {"type": "x"}, secret="wrong").status_code == 400
    r = bclient.post("/api/billing/webhook", content=b"{}")
    assert r.status_code == 400


def test_checkout_then_webhooks_set_plan(bclient, http_mock):
    cust = http_mock.post("https://api.stripe.com/v1/customers").mock(
        return_value=httpx.Response(200, json={"id": "cus_123"})
    )
    cs = http_mock.post("https://api.stripe.com/v1/checkout/sessions").mock(
        return_value=httpx.Response(
            200, json={"id": "cs_1", "url": "https://checkout.stripe.com/c/cs_1"}
        )
    )

    r = bclient.post("/api/billing/checkout")
    assert r.status_code == 200 and r.json()["url"].startswith("https://checkout.stripe.com/")
    assert cust.call_count == 1
    form = dict(x.split("=", 1) for x in cs.calls.last.request.content.decode().split("&"))
    assert form["mode"] == "subscription" and form["customer"] == "cus_123"
    assert form["line_items%5B0%5D%5Bprice%5D"] == "price_pro"
    assert cs.calls.last.request.headers["Authorization"] == "Bearer sk_test_123"
    uid = user(bclient).id
    assert user(bclient).stripe_customer_id == "cus_123"

    done = {
        "type": "checkout.session.completed",
        "livemode": False,
        "data": {
            "object": {
                "mode": "subscription",
                "client_reference_id": str(uid),
                "customer": "cus_123",
                "subscription": "sub_1",
                "payment_status": "paid",
            }
        },
    }
    assert post_event(bclient, done).status_code == 200
    u = user(bclient)
    assert (u.plan, u.stripe_subscription_id, u.subscription_status) == ("pro", "sub_1", "active")
    assert bclient.get("/api/me").json()["user"]["plan"] == "pro"
    assert bclient.post("/api/billing/checkout").status_code == 409  # already pro

    past_due = {
        "type": "customer.subscription.updated",
        "data": {
            "object": {"id": "sub_1", "customer": "cus_123", "status": "past_due", "metadata": {}}
        },
    }
    post_event(bclient, past_due)
    assert user(bclient).plan == "pro"  # grace period

    unpaid = {
        "type": "customer.subscription.updated",
        "data": {"object": {"id": "sub_1", "customer": "cus_123", "status": "unpaid"}},
    }
    post_event(bclient, unpaid)
    assert user(bclient).plan == "free"

    active = {
        "type": "customer.subscription.updated",
        "data": {
            "object": {
                "id": "sub_1",
                "customer": "cus_123",
                "status": "active",
                "metadata": {"user_id": str(uid)},
            }
        },
    }
    post_event(bclient, active)
    assert user(bclient).plan == "pro"

    stale = {
        "type": "customer.subscription.deleted",
        "data": {"object": {"id": "sub_OLD", "customer": "cus_123"}},
    }
    post_event(bclient, stale)
    assert user(bclient).plan == "pro"  # an old subscription's event changes nothing

    deleted = {
        "type": "customer.subscription.deleted",
        "data": {"object": {"id": "sub_1", "customer": "cus_123"}},
    }
    assert post_event(bclient, deleted).json()["received"] is True
    u = user(bclient)
    assert (u.plan, u.subscription_status) == ("free", "canceled")


def test_live_events_ignored_by_default(bclient):
    uid = user(bclient).id
    ev = {
        "type": "checkout.session.completed",
        "livemode": True,
        "data": {
            "object": {
                "mode": "subscription",
                "client_reference_id": str(uid),
                "payment_status": "paid",
            }
        },
    }
    assert "live-mode" in post_event(bclient, ev).json()["result"]
    assert user(bclient).plan == "free"


def test_portal(bclient, http_mock):
    assert bclient.post("/api/billing/portal").status_code == 404  # no customer yet
    with bclient.app.state.session_factory() as s:
        s.get(User, user(bclient).id).stripe_customer_id = "cus_9"
        s.commit()
    http_mock.post("https://api.stripe.com/v1/billing_portal/sessions").mock(
        return_value=httpx.Response(200, json={"url": "https://billing.stripe.com/p/1"})
    )
    assert bclient.post("/api/billing/portal").json() == {"url": "https://billing.stripe.com/p/1"}


def test_billing_not_configured_or_live_key(make_client, settings):
    c = make_client(settings)
    c.headers.update(signup(c))
    assert c.post("/api/billing/checkout").status_code == 503
    live = make_client(
        settings.model_copy(
            update={"stripe_secret_key": "sk_live_x", "stripe_price_id_pro": "price_1"}
        )
    )
    live.headers.update(signup(live, "l@example.com"))
    r = live.post("/api/billing/checkout")
    assert r.status_code == 503 and "Live" in r.json()["detail"]


def test_stripe_error_is_502(bclient, http_mock):
    http_mock.post("https://api.stripe.com/v1/customers").mock(
        return_value=httpx.Response(400, json={"error": {"message": "No such price"}})
    )
    r = bclient.post("/api/billing/checkout")
    assert r.status_code == 502 and "No such price" in r.json()["detail"]
