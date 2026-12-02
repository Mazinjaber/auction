"""Send a user's alert on every channel they set up.

Channels: webhook (Discord/Slack) + email (app/alerts.py), Telegram, phone push via ntfy
(free app, no account), and SMS via Twilio (paid per message, so Pro/admin only).
Every channel fails on its own and is logged; one broken channel never blocks the others.
"""

from __future__ import annotations

import logging
import re

import httpx

from app.alerts import format_alert, send_alert
from app.config import Settings
from app.db import User
from app.models import Lot

log = logging.getLogger(__name__)
NTFY_PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5, "max": 5}
E164 = re.compile(r"^\+[1-9]\d{7,14}$")


def short_text(label: str, lots: list[Lot]) -> str:
    """One SMS-sized summary (SMS is billed per 160-character segment)."""
    first = lots[0]
    ymm = " ".join(str(x) for x in (first.year, first.make, first.model) if x)
    more = f" (+{len(lots) - 1} more)" if len(lots) > 1 else ""
    when = (first.sale_date or "")[:10]
    return (
        f"{label}: {first.source.upper()} lot {first.lot_id} {ymm}{more}. "
        f"{first.location or ''} {('sale ' + when) if when else ''} {first.url or ''}"
    ).strip()[:320]


async def send_telegram(settings: Settings, chat_id: str, text: str, client: httpx.AsyncClient):
    resp = await client.post(
        f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
        json={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True},
        timeout=15,
    )
    resp.raise_for_status()


async def send_ntfy(
    settings: Settings, topic: str, title: str, text: str, client: httpx.AsyncClient
):
    # JSON publishing (not headers) so titles can hold emoji/any language: HTTP headers
    # are ASCII-only. "urgent" = priority 5: louder, long vibration, pop-up; on Android it
    # can break through Do Not Disturb. Tags become emoji icons in the notification.
    resp = await client.post(
        settings.ntfy_base_url.rstrip("/"),
        json={
            "topic": topic,
            "title": title[:200],
            "message": text[:4000],
            "priority": NTFY_PRIORITIES.get(settings.ntfy_priority.lower(), 5),
            "tags": ["rotating_light", "car"],
        },
        timeout=15,
    )
    resp.raise_for_status()


async def send_sms(settings: Settings, to: str, text: str, client: httpx.AsyncClient):
    resp = await client.post(
        f"https://api.twilio.com/2010-04-01/Accounts/{settings.twilio_account_sid}/Messages.json",
        data={"From": settings.twilio_from_number, "To": to, "Body": text},
        auth=(settings.twilio_account_sid, settings.twilio_auth_token),
        timeout=15,
    )
    resp.raise_for_status()


def sms_allowed(settings: Settings, user: User) -> bool:
    configured = bool(settings.twilio_account_sid and settings.twilio_auth_token)
    return configured and bool(user.phone) and (user.plan == "pro" or user.is_admin)


def _push_title_body(label: str, lots: list[Lot], title: str | None) -> tuple[str, str]:
    first = lots[0]
    ymm = " ".join(str(x) for x in (first.year, first.make, first.model) if x) or "Vehicle"
    head = title or f"🚨 New listing: {ymm}"
    bits = [f"{first.source.upper()} lot {first.lot_id}", first.location or ""]
    if first.sale_date:
        bits.append("sale " + first.sale_date[:10])
    if first.current_bid:
        bits.append(f"bid ${first.current_bid:,.0f}")
    more = f" (+{len(lots) - 1} more)" if len(lots) > 1 else ""
    return head, " · ".join(b for b in bits if b) + more + f"\n{label}"


async def notify_user(
    settings: Settings,
    user: User,
    label: str,
    lots: list[Lot],
    client: httpx.AsyncClient | None = None,
    note: str | None = None,
    title: str | None = None,
    session_factory: object | None = None,
) -> dict[str, bool]:
    """Alert one user on all their channels. Returns {channel: delivered}."""
    if not lots:
        return {}
    results = await send_alert(
        settings,
        label,
        lots,
        client,
        email_to=user.email,
        webhook_url=user.alert_webhook_url,
        use_global_channels=user.is_admin,
        note=note,
    )
    text = format_alert(label, lots, note)
    given_title = title  # device pop-ups lead with the vehicle unless a title was given
    title = title or f"New auction listing: {label}"
    own = client is None
    client = client or httpx.AsyncClient(timeout=20)
    jobs = []
    if settings.telegram_bot_token and user.telegram_chat_id:
        jobs.append(("telegram", send_telegram(settings, user.telegram_chat_id, text, client)))
    if user.ntfy_topic:
        jobs.append(("push", send_ntfy(settings, user.ntfy_topic, title, text, client)))
    if sms_allowed(settings, user):
        jobs.append(("sms", send_sms(settings, user.phone, short_text(label, lots), client)))
    if session_factory is not None:  # built-in notifications on every device the user turned on
        from app.webpush import send_web_push

        push_title, push_body = _push_title_body(label, lots, given_title)
        vin_like = len(label) == 17 and " " not in label
        open_url = (f"{settings.public_base_url.rstrip('/')}/?vin={label}" if vin_like
                    else lots[0].url or settings.public_base_url)  # fmt: skip
        try:
            ok = await send_web_push(session_factory, settings, user, push_title, push_body,
                                     open_url, tag=label)  # fmt: skip
            if ok is not None:
                results["device"] = ok
        except Exception as exc:  # noqa: BLE001
            log.error("device push failed for user %s: %s", user.id, type(exc).__name__)
            results["device"] = False
    try:
        for channel, job in jobs:
            try:
                await job
                results[channel] = True
            except Exception as exc:  # noqa: BLE001
                log.error("%s alert failed for user %s: %s", channel, user.id, type(exc).__name__)
                results[channel] = False
    finally:
        if own:
            await client.aclose()
    return results
