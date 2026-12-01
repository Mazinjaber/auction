import httpx
import respx

from app.alerts import format_alert, send_alert
from app.config import Settings
from app.db import (
    User,
    history_for,
    make_engine,
    make_sessionmaker,
    record_sightings,
    run_migrations,
)
from app.models import Lot

VIN = "1HGCM82633A004352"


def _lot(lot_id, **kw):
    return Lot(source="copart", lot_id=lot_id, vin=VIN, **kw)


def test_record_sightings_upsert(tmp_path):
    url = f"sqlite:///{tmp_path}/db.sqlite"
    run_migrations(url)
    factory = make_sessionmaker(make_engine(url))
    with factory() as s:
        a, b = User(email="a@x.com", password_hash="!"), User(email="b@x.com", password_hash="!")
        s.add_all([a, b])
        s.commit()
        new = record_sightings(s, a.id, VIN, [_lot("1", current_bid=100.0), _lot("2")])
        assert [x.lot_id for x in new] == ["1", "2"]
        new = record_sightings(s, a.id, VIN, [_lot("1", current_bid=500.0), _lot("3")])
        assert [x.lot_id for x in new] == ["3"]
        hist = {h["lot_id"]: h for h in history_for(s, a.id, VIN)}
        assert hist["1"]["current_bid"] == 500.0  # data refreshed
        assert len(hist) == 3
        # history is per user: user b sees the same lot as new
        assert [x.lot_id for x in record_sightings(s, b.id, VIN, [_lot("1")])] == ["1"]
        assert len(history_for(s, b.id, VIN)) == 1
    assert record_sightings(factory(), 1, VIN, []) == []


def test_format_alert():
    text = format_alert(
        VIN,
        [
            _lot(
                "9",
                year=2003,
                make="HONDA",
                model="ACCORD",
                damage="FRONT END",
                title_type="SALVAGE",
                sale_date="2026-12-10",
                current_bid=1250,
                location="TX - HOUSTON",
                url="https://x/9",
            )
        ],
    )
    for part in (
        "COPART",
        "Lot 9",
        "2003 HONDA ACCORD",
        "FRONT END",
        "SALVAGE",
        "2026-12-10",
        "$1,250",
        "TX - HOUSTON",
        "https://x/9",
    ):
        assert part in text


@respx.mock
async def test_alert_channels_fail_independently(monkeypatch):
    respx.post("https://hook/x").mock(return_value=httpx.Response(500))
    sent = {}

    def fake_email(settings, subject, text, to):
        sent["to"] = to

    monkeypatch.setattr("app.alerts._send_email_sync", fake_email)
    s = Settings(
        _env_file=None,
        alert_webhook_url="https://hook/x",
        smtp_host="smtp.test",
        alert_email_to="me@example.com",
    )
    result = await send_alert(s, VIN, [_lot("1")])
    assert result == {"webhook": False, "email": True}
    assert sent["to"] == "me@example.com"


async def test_alert_no_lots_or_channels():
    s = Settings(_env_file=None)
    assert await send_alert(s, VIN, []) == {}
    assert await send_alert(s, VIN, [_lot("1")]) == {}


def test_email_uses_starttls(monkeypatch):
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            calls.append(("starttls",))

        def login(self, u, p):
            calls.append(("login", u))

        def send_message(self, msg):
            calls.append(("send", msg["To"]))

    monkeypatch.setattr("app.alerts.smtplib.SMTP", FakeSMTP)
    from app.alerts import _send_email_sync

    s = Settings(_env_file=None, smtp_host="smtp.test", smtp_user="u", smtp_password="p")
    _send_email_sync(s, "subj", "body", "to@example.com")
    assert calls == [
        ("connect", "smtp.test", 587),
        ("starttls",),
        ("login", "u"),
        ("send", "to@example.com"),
    ]


@respx.mock
async def test_user_alert_never_falls_back_to_global_channels():
    hook = respx.post("https://global/hook").mock(return_value=httpx.Response(204))
    s = Settings(_env_file=None, alert_webhook_url="https://global/hook")
    assert await send_alert(s, VIN, [_lot("1")], use_global_channels=False) == {}
    assert hook.call_count == 0
