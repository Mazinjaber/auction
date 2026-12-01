import json
import logging

from sqlalchemy import create_engine

from app.joblock import single_instance
from app.logging_setup import JsonFormatter
from app.ratelimit import RateLimiter
from tests.conftest import DEMO_VIN, signup


def test_rate_limiter_window():
    rl = RateLimiter(limit=2, window_s=60)
    assert rl.check("a") is None and rl.check("a") is None
    retry = rl.check("a")
    assert retry is not None and 0 < retry <= 60
    assert rl.check("b") is None  # separate key
    assert RateLimiter(limit=0).check("x") is None  # 0 = off


def test_search_rate_limited_per_user(make_client, settings):
    c = make_client(settings.model_copy(update={"rate_limit_search_per_minute_user": 2}))
    c.headers.update(signup(c))
    assert c.get("/api/search", params={"vin": DEMO_VIN}).status_code == 200
    assert c.get("/api/search", params={"vin": DEMO_VIN}).status_code == 200
    r = c.get("/api/search", params={"vin": DEMO_VIN})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    # another user is not affected
    other = signup(c, "other@example.com")
    assert c.get("/api/search", params={"vin": DEMO_VIN}, headers=other).status_code == 200


def test_search_rate_limited_per_ip(make_client, settings):
    c = make_client(settings.model_copy(update={"rate_limit_search_per_minute_ip": 1}))
    a, b = signup(c, "a@example.com"), signup(c, "b@example.com")
    assert c.get("/api/search", params={"vin": DEMO_VIN}, headers=a).status_code == 200
    r = c.get("/api/search", params={"vin": DEMO_VIN}, headers=b)
    assert r.status_code == 429 and "IP" in r.json()["detail"]


def test_login_rate_limited(make_client, settings):
    c = make_client(settings.model_copy(update={"rate_limit_auth_per_minute_ip": 3}))
    creds = {"email": "x@example.com", "password": "wrongpass1"}
    codes = [c.post("/api/auth/login", json=creds).status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]


def test_health_reports_db_failure(client):
    client.app.state.engine.dispose()
    client.app.state.engine = create_engine("postgresql+psycopg://x:y@127.0.0.1:1/none")
    r = client.get("/health")
    assert r.status_code == 503 and r.json()["db"] == "error"


def test_json_log_formatter():
    rec = logging.makeLogRecord(
        {
            "name": "app.access",
            "levelname": "INFO",
            "msg": "GET %s",
            "args": ("/x",),
            "status": 200,
            "request_id": "abc",
        }
    )
    out = json.loads(JsonFormatter().format(rec))
    assert out["msg"] == "GET /x" and out["status"] == 200 and out["request_id"] == "abc"
    assert out["level"] == "INFO" and "ts" in out


def test_job_lock_passthrough_on_sqlite(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/x.db")
    with single_instance(engine, "job") as got:
        assert got is True


def test_ping_does_not_touch_db(client):
    client.app.state.engine.dispose()
    client.app.state.engine = create_engine("postgresql+psycopg://x:y@127.0.0.1:1/none")
    assert client.get("/ping").json() == {"ok": True}  # still fine with the DB down


def test_public_base_url_falls_back_to_render(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://avf.onrender.com")
    assert Settings(_env_file=None).public_base_url == "https://avf.onrender.com"
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://cars.example.com")
    assert Settings(_env_file=None).public_base_url == "https://cars.example.com"
