import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

DEMO_VIN = "1HGCM82633A004352"
WEBHOOK = "https://hooks.example.com/alert"
NHTSA_SAMPLE = {
    "Results": [
        {"ModelYear": "2003", "Make": "HONDA", "Model": "Accord", "Trim": "EX", "ErrorCode": "0"}
    ]
}


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path}/test.db",
        enable_mock_provider=True,
        enable_scheduler=False,
        alert_webhook_url=WEBHOOK,
        cache_minutes=15,
    )


@pytest.fixture
def http_mock():
    """Mock every outbound call: NHTSA decode + alert webhook. Nothing real leaves the box."""
    with respx.mock(assert_all_called=False) as router:
        router.get(url__startswith="https://vpic.nhtsa.dot.gov/").mock(
            return_value=httpx.Response(200, json=NHTSA_SAMPLE)
        )
        router.post(WEBHOOK, name="webhook").mock(return_value=httpx.Response(204))
        yield router


@pytest.fixture
def make_client(http_mock):
    clients = []

    def _make(settings: Settings) -> TestClient:
        c = TestClient(create_app(settings))
        c.__enter__()
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client, settings) -> TestClient:
    return make_client(settings)
