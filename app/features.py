"""Routes for: VIN history report, cost calculator, bulk search, alert channels."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth import current_user, get_app_settings, get_session
from app.bulk import parse_vins, rows_to_csv, run_bulk_job
from app.config import Settings
from app.costs import CITY_COORDS, STATE_CENTERS, estimate
from app.db import BulkJob, IndexedListing, PushSubscription, User
from app.history import build_report
from app.models import Lot
from app.notify import E164, notify_user, sms_allowed
from app.plans import PRO_PLANS, ensure_search_quota
from app.vin import validate_vin

router = APIRouter(prefix="/api", tags=["features"])


def _is_pro(user: User) -> bool:
    return user.is_admin or user.plan in PRO_PLANS


# --- 1. VIN history & price report ------------------------------------------------


@router.get("/vin/{vin}/report")
def vin_report(
    vin: str,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
    cfg: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    ok, vin, problem = validate_vin(vin, cfg.require_check_digit)
    if not ok:
        raise HTTPException(status_code=422, detail=problem)
    limit = None if _is_pro(user) else cfg.history_free_entries
    report = build_report(session, vin, limit)
    report["limited"] = report["hidden_entries"] > 0
    return report


# --- 2. Landed-cost calculator ------------------------------------------------------


class EstimateIn(BaseModel):
    source: str = Field(max_length=50)
    bid: float = Field(ge=0, le=10_000_000)
    location: str | None = Field(default=None, max_length=200)
    to_state: str | None = Field(default=None, max_length=2)
    to_city: str | None = Field(default=None, max_length=60)
    buyer_premium_pct: float | None = Field(default=None, ge=0, le=100)
    auction_fee: float | None = Field(default=None, ge=0, le=1_000_000)
    transport: float | None = Field(default=None, ge=0, le=1_000_000)
    other_fees: float = Field(default=0, ge=0, le=1_000_000)
    tax_pct: float = Field(default=0, ge=0, le=100)
    shipping: float = Field(default=0, ge=0, le=1_000_000)


@router.get("/estimate/config")
def estimate_config(
    user: User = Depends(current_user), cfg: Settings = Depends(get_app_settings)
) -> dict[str, Any]:
    region = cfg.allowed_state_set
    cities = sorted(c for c in CITY_COORDS if not region or c.rsplit(", ", 1)[1] in region)
    states = sorted(s for s in STATE_CENTERS if not region or s in region)
    return {"cities": cities, "states": states}


@router.post("/estimate")
def cost_estimate(
    body: EstimateIn,
    user: User = Depends(current_user),
    cfg: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    to_state = (body.to_state or "").upper() or None
    if to_state and to_state not in STATE_CENTERS:
        raise HTTPException(status_code=422, detail="Unknown US state code.")
    return estimate(
        source=body.source.lower(),
        bid=body.bid,
        location=body.location,
        to_state=to_state,
        to_city=body.to_city,
        buyer_premium_pct=body.buyer_premium_pct,
        auction_fee_override=body.auction_fee,
        transport_override=body.transport,
        other_fees=body.other_fees,
        tax_pct=body.tax_pct,
        shipping=body.shipping,
        rate=cfg.transport_rate_per_mile,
        rate_long=cfg.transport_rate_per_mile_long,
        minimum=cfg.transport_min,
    )


# --- 3. Bulk VIN search -------------------------------------------------------------


class BulkIn(BaseModel):
    vins: str | list[str] = Field(description="Pasted text (one per line/comma) or a list")


def _bulk_limit(user: User, cfg: Settings) -> int:
    if user.is_admin:
        return -1
    return cfg.bulk_max_vins_pro if user.plan in PRO_PLANS else cfg.bulk_max_vins_free


def _own_job(session: Session, user: User, job_id: int) -> BulkJob:
    job = session.get(BulkJob, job_id)
    if job is None or job.user_id != user.id:
        raise HTTPException(status_code=404, detail="Bulk search not found.")
    return job


@router.post("/bulk", status_code=202)
async def start_bulk(
    body: BulkIn,
    request: Request,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
    cfg: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    limit = _bulk_limit(user, cfg)
    if limit == 0:
        raise HTTPException(status_code=402, detail="Bulk search is a Pro feature.")
    vins, invalid = parse_vins(body.vins)
    if not vins:
        raise HTTPException(status_code=422, detail="No valid 17-character VINs found.")
    if 0 < limit < len(vins):
        raise HTTPException(
            status_code=402, detail=f"Your plan allows {limit} VINs per bulk search."
        )
    running = session.scalar(
        select(BulkJob.id).where(
            BulkJob.user_id == user.id, BulkJob.status.in_(("queued", "running"))
        )
    )
    if running:
        raise HTTPException(status_code=409, detail="A bulk search is already running.")
    ensure_search_quota(session, user, cfg, needed=len(vins))
    job = BulkJob(user_id=user.id, total=len(vins), vins={"vins": vins})
    session.add(job)
    session.commit()
    task = asyncio.create_task(run_bulk_job(request.app, job.id))
    request.app.state.bulk_tasks.add(task)  # keep a reference until it finishes
    task.add_done_callback(request.app.state.bulk_tasks.discard)
    return {**job.to_dict(include_rows=False), "invalid": invalid}


@router.get("/bulk")
def list_bulk(
    user: User = Depends(current_user), session: Session = Depends(get_session)
) -> list[dict[str, Any]]:
    jobs = session.scalars(
        select(BulkJob)
        .where(BulkJob.user_id == user.id)
        .order_by(BulkJob.created_at.desc())
        .limit(10)
    )
    return [job.to_dict(include_rows=False) for job in jobs]


@router.get("/bulk/{job_id}")
def get_bulk(
    job_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)
) -> dict[str, Any]:
    return _own_job(session, user, job_id).to_dict()


@router.get("/bulk/{job_id}/csv")
def bulk_csv(
    job_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)
) -> Response:
    job = _own_job(session, user, job_id)
    return Response(
        rows_to_csv((job.results or {}).get("rows", [])),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="vin-search-{job_id}.csv"'},
    )


# --- 4. Alert channels + test alert ---------------------------------------------------


class AlertSettingsIn(BaseModel):
    phone: str | None = Field(default=None, max_length=20)
    sale_reminders: bool | None = None


@router.patch("/me/alerts")
def update_alert_settings(
    body: AlertSettingsIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    if body.phone is not None:
        phone = body.phone.replace(" ", "").replace("-", "")
        if phone and not E164.match(phone):
            raise HTTPException(
                status_code=422, detail="Phone must be in international format, e.g. +15551234567"
            )
        user.phone = phone or None
    if body.sale_reminders is not None:
        user.sale_reminders = body.sale_reminders
    session.commit()
    return user.to_dict()


@router.get("/me/alerts/channels")
def alert_channels(
    user: User = Depends(current_user), cfg: Settings = Depends(get_app_settings)
) -> dict[str, Any]:
    """What the server supports, so the UI only shows working options."""
    return {
        "telegram": bool(cfg.telegram_bot_token and cfg.telegram_bot_username),
        "sms": bool(cfg.twilio_account_sid and cfg.twilio_auth_token),
        "sms_allowed": sms_allowed(cfg, user) or (_is_pro(user) and bool(cfg.twilio_auth_token)),
        "email": bool(cfg.smtp_host),
        "push": True,
        "ntfy_base_url": cfg.ntfy_base_url,
        "reminder_hours": cfg.reminder_hours,
    }


@router.post("/me/telegram/link")
def telegram_link(
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
    cfg: Settings = Depends(get_app_settings),
) -> dict[str, str]:
    if not (cfg.telegram_bot_token and cfg.telegram_bot_username):
        raise HTTPException(status_code=503, detail="Telegram alerts aren't set up yet.")
    user.telegram_link_code = secrets.token_urlsafe(12)
    session.commit()
    return {"url": f"https://t.me/{cfg.telegram_bot_username}?start={user.telegram_link_code}"}


@router.delete("/me/telegram", status_code=204)
def telegram_unlink(user: User = Depends(current_user), session: Session = Depends(get_session)):
    user.telegram_chat_id = None
    user.telegram_link_code = None
    session.commit()


@router.post("/me/ntfy")
def ntfy_enable(
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
    cfg: Settings = Depends(get_app_settings),
) -> dict[str, str]:
    """Create a private, hard-to-guess push topic. The user subscribes to it in the ntfy app."""
    user.ntfy_topic = "avf-" + secrets.token_urlsafe(18).replace("_", "x").replace("-", "y")
    session.commit()
    return {"topic": user.ntfy_topic, "url": f"{cfg.ntfy_base_url.rstrip('/')}/{user.ntfy_topic}"}


@router.delete("/me/ntfy", status_code=204)
def ntfy_disable(user: User = Depends(current_user), session: Session = Depends(get_session)):
    user.ntfy_topic = None
    session.commit()


@router.post("/me/test-alert")
async def test_alert(
    request: Request,
    user: User = Depends(current_user),
    cfg: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    sample = Lot(
        source="test", lot_id="TEST-1", vin="1HGCM82633A004352", year=2003, make="HONDA",
        model="ACCORD", damage="FRONT END", location="TX - HOUSTON",
        url=cfg.public_base_url, current_bid=1250.0,
    )  # fmt: skip
    results = await notify_user(
        cfg, user, "test alert", [sample], request.app.state.http,
        session_factory=request.app.state.session_factory,
    )  # fmt: skip
    if not results:
        raise HTTPException(status_code=400, detail="No alert channel is set up yet.")
    return {"channels": results}


# --- built-in notifications (Web Push) ----------------------------------------------

# The server POSTs to the endpoint the browser gives us, so only real push services are
# accepted (stops anyone pointing the server at other hosts).
PUSH_HOST_SUFFIXES = (
    "fcm.googleapis.com", "android.googleapis.com", "push.apple.com",
    "push.services.mozilla.com", "notify.windows.com",
)  # fmt: skip


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=20, max_length=200)
    auth: str = Field(min_length=8, max_length=100)


class PushSubscribeIn(BaseModel):
    endpoint: str = Field(min_length=20, max_length=1000)
    keys: PushKeys
    label: str | None = Field(default=None, max_length=120)


class PushUnsubscribeIn(BaseModel):
    endpoint: str = Field(max_length=1000)


def _check_push_endpoint(endpoint: str) -> None:
    from urllib.parse import urlparse

    p = urlparse(endpoint)
    host = (p.hostname or "").lower()
    ok = p.scheme == "https" and any(
        host == s or host.endswith("." + s) for s in PUSH_HOST_SUFFIXES
    )
    if not ok:
        raise HTTPException(status_code=422, detail="Not a recognized browser push service.")


@router.get("/push/key")
def push_public_key(
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
    cfg: Settings = Depends(get_app_settings),
) -> dict[str, str]:
    from app.webpush import vapid_keys

    return {"public_key": vapid_keys(session, cfg)[1]}


@router.post("/push/subscribe", status_code=201)
def push_subscribe(
    body: PushSubscribeIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    _check_push_endpoint(body.endpoint)
    row = session.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if row is None:
        row = PushSubscription(endpoint=body.endpoint, user_id=user.id, p256dh="", auth="")
        session.add(row)
    row.user_id = user.id  # a device that logs into another account moves with it
    row.p256dh, row.auth = body.keys.p256dh, body.keys.auth
    row.label = (body.label or "").strip()[:120] or None
    session.commit()
    return row.to_dict()


@router.delete("/push/subscribe", status_code=204)
def push_unsubscribe(
    body: PushUnsubscribeIn,
    user: User = Depends(current_user),
    session: Session = Depends(get_session),
):
    mine = (PushSubscription.endpoint == body.endpoint, PushSubscription.user_id == user.id)
    row = session.scalar(select(PushSubscription).where(*mine))
    if row:
        session.delete(row)
        session.commit()


@router.get("/push/devices")
def push_devices(
    user: User = Depends(current_user), session: Session = Depends(get_session)
) -> list[dict[str, Any]]:
    rows = session.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id)
                           .order_by(PushSubscription.created_at))  # fmt: skip
    return [r.to_dict() for r in rows]


@router.delete("/push/devices/{device_id}", status_code=204)
def push_device_remove(
    device_id: int, user: User = Depends(current_user), session: Session = Depends(get_session)
):
    row = session.get(PushSubscription, device_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="Device not found.")
    session.delete(row)
    session.commit()


class TelegramUpdate(BaseModel):
    message: dict[str, Any] | None = None


@router.post("/telegram/webhook", include_in_schema=False)
async def telegram_webhook(
    update: TelegramUpdate,
    request: Request,
    session: Session = Depends(get_session),
    cfg: Settings = Depends(get_app_settings),
    secret: str | None = Header(default=None, alias="X-Telegram-Bot-Api-Secret-Token"),
) -> dict[str, bool]:
    if not cfg.telegram_webhook_secret or not secrets.compare_digest(
        secret or "", cfg.telegram_webhook_secret
    ):
        raise HTTPException(status_code=401, detail="Bad webhook secret.")
    msg = update.message or {}
    text = str(msg.get("text") or "")
    chat_id = str((msg.get("chat") or {}).get("id") or "")
    if text.startswith("/start ") and chat_id:
        code = text.split(" ", 1)[1].strip()
        user = session.scalar(select(User).where(User.telegram_link_code == code)) if code else None
        reply = "That link has expired. Open the app and tap Connect Telegram again."
        if user:
            user.telegram_chat_id, user.telegram_link_code = chat_id, None
            session.commit()
            reply = "Connected! You'll get Auction VIN Finder alerts here."
        with contextlib.suppress(Exception):  # the link itself already worked
            await request.app.state.http.post(
                f"https://api.telegram.org/bot{cfg.telegram_bot_token}/sendMessage",
                json={"chat_id": chat_id, "text": reply},
                timeout=15,
            )
    return {"ok": True}


@router.post("/admin/index/{source}", status_code=202)
async def admin_reindex(
    source: str, request: Request, user: User = Depends(current_user)
) -> dict[str, Any]:
    """Re-crawl an indexed source now (runs in the background, a few minutes)."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin only.")
    if source != "publicsurplus":
        raise HTTPException(status_code=404, detail="Unknown indexed source.")
    from app.main import run_publicsurplus_index

    task = asyncio.create_task(run_publicsurplus_index(request.app))
    request.app.state.bulk_tasks.add(task)
    task.add_done_callback(request.app.state.bulk_tasks.discard)
    return {"started": True}


@router.get("/admin/index")
def admin_index_status(
    user: User = Depends(current_user), session: Session = Depends(get_session)
) -> dict[str, Any]:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin only.")
    rows = session.execute(
        select(IndexedListing.source, IndexedListing.active, func.count(IndexedListing.id),
               func.max(IndexedListing.last_seen))
        .group_by(IndexedListing.source, IndexedListing.active)
    ).all()  # fmt: skip
    out: dict[str, Any] = {}
    for source, active, count, last in rows:
        s = out.setdefault(source, {"active": 0, "ended": 0, "last_crawl": None})
        s["active" if active else "ended"] += count
        s["last_crawl"] = max(filter(None, [s["last_crawl"], str(last)]), default=None)
    return out


@router.get("/admin/jobs")
def admin_jobs(request: Request, user: User = Depends(current_user)) -> dict[str, Any]:
    """Background jobs and their next run (None = paused: something is wrong)."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin only.")
    scheduler = request.app.state.scheduler
    if scheduler is None:
        return {"scheduler": "off", "jobs": {}}
    return {
        "scheduler": "running" if scheduler.running else "stopped",
        "jobs": {
            j.id: (j.next_run_time.isoformat() if j.next_run_time else None)
            for j in scheduler.get_jobs()
        },
    }


class TelegramSetupIn(BaseModel):
    action: Literal["set", "delete"] = "set"


@router.post("/admin/telegram/setup")
async def telegram_setup(
    body: TelegramSetupIn,
    request: Request,
    user: User = Depends(current_user),
    cfg: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    """Point the Telegram bot at this server (run once after setting the bot token)."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin only.")
    if not (cfg.telegram_bot_token and cfg.telegram_webhook_secret):
        raise HTTPException(status_code=503, detail="Set TELEGRAM_BOT_TOKEN and _WEBHOOK_SECRET.")
    base = f"https://api.telegram.org/bot{cfg.telegram_bot_token}"
    if body.action == "delete":
        resp = await request.app.state.http.post(f"{base}/deleteWebhook", timeout=15)
    else:
        resp = await request.app.state.http.post(
            f"{base}/setWebhook",
            json={
                "url": f"{cfg.public_base_url.rstrip('/')}/api/telegram/webhook",
                "secret_token": cfg.telegram_webhook_secret,
                "allowed_updates": ["message"],
            },
            timeout=15,
        )
    data = resp.json() if resp.content else {}
    return {"ok": bool(data.get("ok")), "description": data.get("description")}
