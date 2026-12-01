"""Stripe billing (test mode): Checkout for Pro, billing portal, signed webhook."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import current_user, get_app_settings, get_session
from app.config import Settings
from app.db import User

log = logging.getLogger(__name__)
STRIPE_API = "https://api.stripe.com/v1"
ACTIVE_STATUSES = {"active", "trialing", "past_due"}  # past_due = grace period while retrying
SIGNATURE_TOLERANCE_S = 300


class SignatureError(Exception):
    pass


# --- webhook signatures (Stripe's documented scheme) ---------------------------


def sign_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    """Build a `Stripe-Signature` header value. Used by tests and local tooling."""
    ts = int(timestamp if timestamp is not None else time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def verify_signature(
    payload: bytes, header: str | None, secret: str, tolerance_s: int = SIGNATURE_TOLERANCE_S
) -> dict[str, Any]:
    if not header:
        raise SignatureError("missing Stripe-Signature header")
    parts: dict[str, list[str]] = {}
    for item in header.split(","):
        key, _, value = item.strip().partition("=")
        parts.setdefault(key, []).append(value)
    try:
        ts = int(parts["t"][0])
    except (KeyError, ValueError, IndexError) as exc:
        raise SignatureError("bad timestamp") from exc
    if abs(time.time() - ts) > tolerance_s:
        raise SignatureError("timestamp outside tolerance (possible replay)")
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, sig) for sig in parts.get("v1", [])):
        raise SignatureError("signature mismatch")
    try:
        return json.loads(payload)
    except ValueError as exc:
        raise SignatureError("payload is not JSON") from exc


# --- Stripe REST helpers ---------------------------------------------------------


def _require_stripe(settings: Settings) -> None:
    if not (settings.stripe_secret_key and settings.stripe_price_id_pro):
        raise HTTPException(status_code=503, detail="Billing is not configured yet.")
    is_test = settings.stripe_secret_key.startswith(("sk_test_", "rk_test_"))
    if not is_test and not settings.stripe_allow_live:
        raise HTTPException(
            status_code=503, detail="Live Stripe keys are disabled (set STRIPE_ALLOW_LIVE=true)."
        )


async def stripe_post(
    client: httpx.AsyncClient, settings: Settings, path: str, data: dict[str, Any]
) -> dict[str, Any]:
    try:
        resp = await client.post(
            f"{STRIPE_API}{path}",
            data={k: str(v) for k, v in data.items() if v is not None},
            headers={"Authorization": f"Bearer {settings.stripe_secret_key}"},
            timeout=20,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Could not reach Stripe.") from exc
    body = resp.json() if resp.content else {}
    if resp.status_code >= 400:
        msg = (body.get("error") or {}).get("message", "Stripe error")
        log.error("stripe %s failed: %s %s", path, resp.status_code, msg)
        raise HTTPException(status_code=502, detail=f"Stripe: {msg}")
    return body


async def ensure_customer(
    client: httpx.AsyncClient, settings: Settings, session: Session, user: User
) -> str:
    if user.stripe_customer_id:
        return user.stripe_customer_id
    customer = await stripe_post(
        client, settings, "/customers", {"email": user.email, "metadata[user_id]": user.id}
    )
    user.stripe_customer_id = customer["id"]
    session.commit()
    return customer["id"]


# --- webhook event handling ------------------------------------------------------


def _find_user(session: Session, obj: dict[str, Any]) -> User | None:
    meta = obj.get("metadata") or {}
    for raw_id in (obj.get("client_reference_id"), meta.get("user_id")):
        if raw_id and str(raw_id).isdigit():
            user = session.get(User, int(raw_id))
            if user:
                return user
    customer = obj.get("customer")
    if customer:
        return session.scalar(select(User).where(User.stripe_customer_id == customer))
    return None


def apply_event(session: Session, event: dict[str, Any]) -> str:
    """Update the user's plan from a Stripe event. Idempotent. Returns what happened."""
    etype = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}
    user = _find_user(session, obj)
    if user is None:
        return "ignored: no matching user"

    if etype == "checkout.session.completed":
        if obj.get("mode") != "subscription":
            return "ignored: not a subscription checkout"
        user.stripe_customer_id = obj.get("customer") or user.stripe_customer_id
        user.stripe_subscription_id = obj.get("subscription") or user.stripe_subscription_id
        if obj.get("payment_status") in ("paid", "no_payment_required"):
            user.plan = "pro"
            user.subscription_status = "active"
    elif etype in ("customer.subscription.created", "customer.subscription.updated"):
        sub_id, status = obj.get("id"), obj.get("status")
        current = user.stripe_subscription_id
        if current and sub_id != current and status not in ACTIVE_STATUSES:
            return "ignored: event for an old subscription"
        user.stripe_customer_id = obj.get("customer") or user.stripe_customer_id
        user.stripe_subscription_id = sub_id
        user.subscription_status = status
        user.plan = "pro" if status in ACTIVE_STATUSES else "free"
    elif etype == "customer.subscription.deleted":
        if user.stripe_subscription_id not in (None, obj.get("id")):
            return "ignored: event for an old subscription"
        user.plan = "free"
        user.subscription_status = "canceled"
    else:
        return f"ignored: {etype}"
    session.commit()
    log.info("stripe %s -> user %s plan=%s", etype, user.id, user.plan)
    return f"user {user.id} plan={user.plan}"


# --- routes ------------------------------------------------------------------------

router = APIRouter(prefix="/api/billing", tags=["billing"])


@router.post("/checkout")
async def checkout(
    request: Request,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, str]:
    _require_stripe(settings)
    if user.plan == "pro" and user.subscription_status in ACTIVE_STATUSES:
        raise HTTPException(status_code=409, detail="You're already on Pro.")
    client = request.app.state.http
    customer = await ensure_customer(client, settings, session, user)
    base = settings.public_base_url.rstrip("/")
    cs = await stripe_post(
        client,
        settings,
        "/checkout/sessions",
        {
            "mode": "subscription",
            "customer": customer,
            "client_reference_id": user.id,
            "line_items[0][price]": settings.stripe_price_id_pro,
            "line_items[0][quantity]": 1,
            "metadata[user_id]": user.id,
            "subscription_data[metadata][user_id]": user.id,
            "allow_promotion_codes": "true",
            "success_url": f"{base}/?billing=success",
            "cancel_url": f"{base}/?billing=cancel",
        },
    )
    return {"url": cs["url"]}


@router.post("/portal")
async def portal(
    request: Request,
    user: User = Depends(current_user),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, str]:
    _require_stripe(settings)
    if not user.stripe_customer_id:
        raise HTTPException(status_code=404, detail="No billing account yet. Upgrade first.")
    ps = await stripe_post(
        request.app.state.http,
        settings,
        "/billing_portal/sessions",
        {"customer": user.stripe_customer_id, "return_url": settings.public_base_url},
    )
    return {"url": ps["url"]}


@router.post("/webhook", include_in_schema=False)
async def webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    if not settings.stripe_webhook_secret:
        raise HTTPException(status_code=503, detail="Webhook secret not configured.")
    payload = await request.body()
    try:
        event = verify_signature(payload, stripe_signature, settings.stripe_webhook_secret)
    except SignatureError as exc:
        log.warning("rejected stripe webhook: %s", exc)
        raise HTTPException(status_code=400, detail="Invalid signature.") from exc
    if event.get("livemode") and not settings.stripe_allow_live:
        return {"received": True, "result": "ignored: live-mode event"}
    return {"received": True, "result": apply_event(session, event)}
