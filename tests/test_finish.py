"""Final fixes: HEAD for uptime monitors, password reset, Texas filter on keyword searches."""

from app.config import Settings
from app.registry import build_providers
from tests.conftest import signup


def test_head_requests_for_uptime_monitors(client):
    for path in ("/", "/ping", "/health"):
        assert client.head(path).status_code == 200, path


def _reset_token_from_admin(c, email):
    r = c.post("/api/auth/admin-reset-link", json={"email": email},
               headers={"X-API-Key": "admin-key-for-tests"})  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()["url"].split("reset=")[1]


def test_password_reset_flow(make_client, settings):
    c = make_client(settings.model_copy(update={"api_key": "admin-key-for-tests"}))
    user_headers = signup(c, "forgetful@example.com", "old-password-1")
    token = _reset_token_from_admin(c, "forgetful@example.com")

    assert (
        c.post("/api/auth/reset", json={"token": "garbage", "password": "x" * 8}).status_code == 400
    )
    assert c.post("/api/auth/reset", json={"token": token, "password": "short"}).status_code == 422
    r = c.post("/api/auth/reset", json={"token": token, "password": "new-password-2"})
    assert r.status_code == 200 and r.json()["access_token"]
    # the link works once: the password changed, so the same token is now rejected
    assert (
        c.post("/api/auth/reset", json={"token": token, "password": "another-pw-3"}).status_code
        == 400
    )
    old = c.post(
        "/api/auth/login", json={"email": "forgetful@example.com", "password": "old-password-1"}
    )
    new = c.post(
        "/api/auth/login", json={"email": "forgetful@example.com", "password": "new-password-2"}
    )
    assert old.status_code == 401 and new.status_code == 200
    # customers can't create reset links; unknown emails 404 for the admin
    assert c.post("/api/auth/admin-reset-link", json={"email": "forgetful@example.com"},
                  headers=user_headers).status_code == 403  # fmt: skip
    assert c.post("/api/auth/admin-reset-link", json={"email": "nobody@example.com"},
                  headers={"X-API-Key": "admin-key-for-tests"}).status_code == 404  # fmt: skip


def test_forgot_password_same_answer_for_any_email(anon_client):
    known = signup(anon_client, "real@example.com")
    assert known
    a = anon_client.post("/api/auth/forgot", json={"email": "real@example.com"}).json()
    b = anon_client.post("/api/auth/forgot", json={"email": "nobody@example.com"}).json()
    assert a == b and a["email_enabled"] is False  # no SMTP in tests: tells user to ask owner


def test_forgot_password_sends_email_when_smtp_set(make_client, settings, monkeypatch):
    sent = {}

    def fake_send(cfg, subject, text, to):
        sent.update(subject=subject, text=text, to=to)

    monkeypatch.setattr("app.alerts._send_email_sync", fake_send)
    c = make_client(settings.model_copy(update={"smtp_host": "smtp.test"}))
    signup(c, "mail@example.com")
    r = c.post("/api/auth/forgot", json={"email": "mail@example.com"}).json()
    assert r["email_enabled"] is True and sent["to"] == "mail@example.com"
    assert "/?reset=" in sent["text"]


def test_keyword_searches_get_the_texas_filter_too():
    s = Settings(_env_file=None, apify_token="t", allowed_states="TX", enable_bidcars=False,
                 enable_publicsurplus=False)  # fmt: skip
    by_name = {p.name: p for p in build_providers(s)}
    assert by_name["copart"].keyword_template["locationStates"] == ["TX"]
    assert by_name["hibid"].keyword_template["state"] == "TX"
    open_ = {p.name: p for p in build_providers(Settings(_env_file=None, apify_token="t"))}
    assert "locationStates" not in open_["copart"].keyword_template
