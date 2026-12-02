"""Built-in notifications via the Web Push standard (phone + laptop, no extra app).

The browser's own push service (Google/Apple/Mozilla) delivers the message within
seconds, even when the site isn't open. Messages are end-to-end encrypted for each
device. The app signs them with a VAPID key pair it creates once and keeps in the DB.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import AppKV, PushSubscription, User, utcnow

log = logging.getLogger(__name__)
_KEY_PRIV, _KEY_PUB = "vapid_private_pem", "vapid_public_b64"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _new_keys() -> tuple[str, str]:
    priv = ec.generate_private_key(ec.SECP256R1())
    pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    pub = priv.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return pem, _b64url(pub)


def vapid_keys(session: Session, settings: Settings) -> tuple[str, str]:
    """(private PEM, public key for the browser). Env vars win; else created once and stored."""
    if settings.vapid_private_key and settings.vapid_public_key:
        return settings.vapid_private_key.replace("\\n", "\n"), settings.vapid_public_key
    rows = {r.key: r.value for r in session.scalars(
        select(AppKV).where(AppKV.key.in_((_KEY_PRIV, _KEY_PUB))))}  # fmt: skip
    if _KEY_PRIV in rows and _KEY_PUB in rows:
        return rows[_KEY_PRIV], rows[_KEY_PUB]
    pem, pub = _new_keys()
    session.add_all([AppKV(key=_KEY_PRIV, value=pem), AppKV(key=_KEY_PUB, value=pub)])
    try:
        session.commit()
    except IntegrityError:  # another instance created them at the same moment
        session.rollback()
        return vapid_keys(session, settings)
    log.info("created Web Push (VAPID) keys")
    return pem, pub


def _send_one(sub: PushSubscription, payload: str, private_pem: str, subject: str, ttl: int):
    from py_vapid import Vapid
    from pywebpush import webpush

    return webpush(
        subscription_info={
            "endpoint": sub.endpoint,
            "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
        },
        data=payload,
        vapid_private_key=Vapid.from_pem(private_pem.encode()),
        vapid_claims={"sub": subject},
        ttl=ttl,
        headers={"Urgency": "high"},  # deliver right away, even to a phone on battery saver
        timeout=10,
    )


def build_payload(title: str, body: str, url: str, tag: str) -> str:
    return json.dumps({"title": title[:120], "body": body[:400], "url": url, "tag": tag[:60]})


async def send_web_push(
    session_factory: Any, settings: Settings, user: User, title: str, body: str, url: str, tag: str
) -> bool | None:
    """Push to every device the user turned on. None = no devices; True = at least one got it."""
    from pywebpush import WebPushException

    with session_factory() as session:
        subs = list(session.scalars(select(PushSubscription).where(
            PushSubscription.user_id == user.id)))  # fmt: skip
        if not subs:
            return None
        private_pem, _ = vapid_keys(session, settings)
    payload = build_payload(title, body, url, tag)
    subject = settings.vapid_subject or "mailto:alerts@auction-vin-finder.invalid"
    delivered, gone = False, []
    for sub in subs:
        try:
            await asyncio.to_thread(_send_one, sub, payload, private_pem, subject, 86_400)
            delivered = True
            with session_factory() as session:
                row = session.get(PushSubscription, sub.id)
                if row:
                    row.last_ok_at = utcnow()
                    session.commit()
        except WebPushException as exc:
            status = getattr(exc.response, "status_code", None)
            if status in (404, 410):  # the browser unsubscribed this device
                gone.append(sub.id)
            else:
                log.warning("web push failed (%s) for user %s", status, user.id)
        except Exception as exc:  # noqa: BLE001 - one device must not block the others
            log.warning("web push error for user %s: %s", user.id, type(exc).__name__)
    if gone:
        with session_factory() as session:
            for sid in gone:
                row = session.get(PushSubscription, sid)
                if row:
                    session.delete(row)
            session.commit()
    return delivered
