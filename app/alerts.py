"""Send alerts about new lots via webhook (Discord/Slack) and/or email."""

from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage

import httpx

from app.config import Settings
from app.models import Lot

log = logging.getLogger(__name__)


def _money(v: float | None) -> str:
    return f"${v:,.0f}" if v is not None else "-"


def format_alert(label: str, lots: list[Lot], note: str | None = None) -> str:
    """`label` is a VIN or a description such as "saved search 'honda accord'"."""
    target = f"VIN {label}" if len(label) == 17 and " " not in label else label
    lines = [f"New auction listing(s) for {target}:"]
    for lot in lots:
        ymm = " ".join(str(x) for x in (lot.year, lot.make, lot.model) if x) or "Unknown vehicle"
        lines += [
            "",
            f"[{lot.source.upper()}] Lot {lot.lot_id}: {ymm}",
            f"  Damage: {lot.damage or '-'} | Title: {lot.title_type or '-'}",
            f"  Sale date: {lot.sale_date or '-'} | Bid: {_money(lot.current_bid)}"
            + (f" | Buy now: {_money(lot.buy_now)}" if lot.buy_now else ""),
            f"  Location: {lot.location or '-'}",
            f"  {lot.url or '(no link)'}",
        ]
    if note:
        lines += ["", note]
    return "\n".join(lines)


async def send_webhook(url: str, text: str, client: httpx.AsyncClient | None = None) -> None:
    """POST a payload that both Discord (`content`) and Slack (`text`) accept."""
    payload = {"content": text[:1900], "text": text}
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        resp = await client.post(url, json=payload, timeout=15)
        resp.raise_for_status()
    finally:
        if own:
            await client.aclose()


def _send_email_sync(settings: Settings, subject: str, text: str, to: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from or settings.smtp_user
    msg["To"] = to
    msg.set_content(text)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
        smtp.starttls()
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(msg)


async def send_email(settings: Settings, subject: str, text: str, to: str | None = None) -> None:
    await asyncio.to_thread(
        _send_email_sync, settings, subject, text, to or settings.alert_email_to
    )


async def send_alert(
    settings: Settings,
    vin: str,
    lots: list[Lot],
    client: httpx.AsyncClient | None = None,
    email_to: str | None = None,
    webhook_url: str | None = None,
    use_global_channels: bool = True,
    note: str | None = None,
) -> dict[str, bool]:
    """Send on every configured channel. Each channel fails independently and is logged.

    Per-user channels (`email_to`, `webhook_url`) are used first. The global
    ALERT_WEBHOOK_URL / ALERT_EMAIL_TO are only a fallback when `use_global_channels`
    is True (the admin), so one customer's VINs never reach another's channel.
    """
    if not lots:
        return {}
    text = format_alert(vin, lots, note)
    results: dict[str, bool] = {}
    if use_global_channels:
        webhook_url = webhook_url or settings.alert_webhook_url
        email_to = email_to or settings.alert_email_to
    hook = webhook_url
    if hook:
        try:
            await send_webhook(hook, text, client)
            results["webhook"] = True
        except Exception as exc:  # noqa: BLE001
            log.error("webhook alert failed for %s: %s", vin, type(exc).__name__)
            results["webhook"] = False
    to = email_to
    if settings.smtp_host and to and not to.endswith("@localhost"):
        try:
            await send_email(settings, f"New auction listing: {vin}", text, to)
            results["email"] = True
        except Exception as exc:  # noqa: BLE001
            log.error("email alert failed for %s: %s", vin, type(exc).__name__)
            results["email"] = False
    if not results:
        log.info("new lots for %s but no alert channel configured", vin)
    return results
