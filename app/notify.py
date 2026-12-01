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
    resp = await client.post(
        f"{settings.ntfy_base_url.rstrip('/')}/{topic}",
        content=text[:4000].encode(),
        # "urgent" (ntfy priority 5): louder, longer vibration, pop-up; on Android it can
        # break through Do Not Disturb. Tags become emoji icons in the notification.
        headers={
            "Title": title[:200],
            "Tags": "rotating_light,car",
            "Priority": settings.ntfy_priority,
        },  # fmt: skip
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


async def notify_user(
    settings: Settings,
    user: User,
    label: str,
    lots: list[Lot],
    client: httpx.AsyncClient | None = None,
    note: str | None = None,
    title: str | None = None,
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
