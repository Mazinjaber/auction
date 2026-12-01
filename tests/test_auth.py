import jwt

from app.auth import hash_password, verify_password
from tests.conftest import signup


def test_password_hashing_is_argon2():
    h = hash_password("correct horse")
    assert h.startswith("$argon2")
    assert verify_password(h, "correct horse")
    assert not verify_password(h, "wrong")
    assert not verify_password("!", "anything")  # unusable hash never verifies


def test_signup_login_me(anon_client):
    r = anon_client.post(
        "/api/auth/signup", json={"email": "New@Example.com", "password": "pass1234"}
    )
    assert r.status_code == 201
    body = r.json()
    assert body["token_type"] == "bearer" and body["user"]["email"] == "new@example.com"
    assert body["user"]["plan"] == "free"

    dup = anon_client.post(
        "/api/auth/signup", json={"email": "new@example.com", "password": "pass1234"}
    )
    assert dup.status_code == 409

    bad = anon_client.post(
        "/api/auth/login", json={"email": "new@example.com", "password": "nope1234"}
    )
    assert bad.status_code == 401
    unknown = anon_client.post(
        "/api/auth/login", json={"email": "x@example.com", "password": "pass1234"}
    )
    assert unknown.status_code == 401

    ok = anon_client.post(
        "/api/auth/login", json={"email": "NEW@example.com", "password": "pass1234"}
    )
    assert ok.status_code == 200
    token = ok.json()["access_token"]
    me = anon_client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["user"]["email"] == "new@example.com"
    assert me["usage"]["limits"] == {
        "max_watched": 3,
        "searches_per_day": 10,
        "max_saved_searches": 0,
    }


def test_signup_validation(anon_client):
    assert (
        anon_client.post(
            "/api/auth/signup", json={"email": "bad", "password": "pass1234"}
        ).status_code
        == 422
    )
    assert (
        anon_client.post(
            "/api/auth/signup", json={"email": "a@b.com", "password": "short"}
        ).status_code
        == 422
    )


def test_signup_can_be_disabled(make_client, settings):
    c = make_client(settings.model_copy(update={"allow_signup": False}))
    r = c.post("/api/auth/signup", json={"email": "a@b.com", "password": "pass1234"})
    assert r.status_code == 403


def test_bad_and_forged_tokens_rejected(anon_client, settings):
    assert anon_client.get("/api/me").status_code == 401
    assert (
        anon_client.get("/api/me", headers={"Authorization": "Bearer garbage"}).status_code == 401
    )
    forged = jwt.encode(
        {"sub": "1"}, "not-the-real-secret-but-long-enough-0123456789", algorithm="HS256"
    )
    assert (
        anon_client.get("/api/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    )


def test_users_cannot_see_each_others_data(anon_client):
    a = signup(anon_client, "a@example.com")
    b = signup(anon_client, "b@example.com")
    anon_client.post("/api/watchlist", json={"vin": "1HGCM82633A004352"}, headers=a)
    assert len(anon_client.get("/api/watchlist", headers=a).json()) == 1
    assert anon_client.get("/api/watchlist", headers=b).json() == []
    assert anon_client.delete("/api/watchlist/1HGCM82633A004352", headers=b).status_code == 404
    # both can watch the same VIN
    assert (
        anon_client.post("/api/watchlist", json={"vin": "1HGCM82633A004352"}, headers=b).status_code
        == 201
    )


def test_webhook_url_must_be_public_https(client):
    for bad in (
        "http://example.com/x",
        "https://localhost/x",
        "https://127.0.0.1/x",
        "https://10.0.0.5/hook",
        "https://169.254.169.254/latest",
        "ftp://x",
    ):
        assert client.patch("/api/me", json={"alert_webhook_url": bad}).status_code == 422, bad
    r = client.patch("/api/me", json={"alert_webhook_url": ""})
    assert r.status_code == 200 and r.json()["alert_webhook_url"] is None


def test_short_jwt_secret_rejected():
    import pytest

    from app.config import Settings

    with pytest.raises(ValueError):
        Settings(_env_file=None, jwt_secret="too-short")


def test_admin_routes(make_client, settings):
    c = make_client(settings.model_copy(update={"api_key": "admin-key-for-tests"}))
    user = signup(c, "customer@example.com")
    admin = {"X-API-Key": "admin-key-for-tests"}
    # customers can't use admin routes
    assert (
        c.post(
            "/api/admin/users/plan",
            json={"email": "customer@example.com", "plan": "pro"},
            headers=user,
        ).status_code
        == 403
    )
    r = c.post(
        "/api/admin/users/plan",
        json={"email": "Customer@Example.com", "plan": "pro"},
        headers=admin,
    )
    assert r.status_code == 200 and r.json()["plan"] == "pro"
    assert c.get("/api/me", headers=user).json()["user"]["plan"] == "pro"
    assert (
        c.post(
            "/api/admin/users/plan",
            json={"email": "customer@example.com", "plan": "gold"},
            headers=admin,
        ).status_code
        == 422
    )
    assert (
        c.post(
            "/api/admin/users/plan",
            json={"email": "nobody@example.com", "plan": "pro"},
            headers=admin,
        ).status_code
        == 404
    )
    c.post("/api/watchlist", json={"vin": "1HGCM82633A004352"}, headers=user)
    assert c.delete("/api/admin/users/customer@example.com", headers=user).status_code == 403
    assert c.delete("/api/admin/users/customer@example.com", headers=admin).status_code == 204
    assert c.get("/api/me", headers=user).status_code == 401  # account is gone
    assert c.delete("/api/admin/users/admin@localhost", headers=admin).status_code == 400
