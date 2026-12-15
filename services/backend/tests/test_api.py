import pytest
from fastapi.testclient import TestClient

from smell.config import get_settings
from smell.main import app


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("ENABLE_LIVE_MODEL", "false")
    for name in ("DATABASE_URL", "REDIS_URL", "TG_API_ID", "TG_API_HASH"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("TG_SESSION_PATH", str(tmp_path / "telegram"))
    monkeypatch.setenv("MODEL_SETTINGS_PATH", str(tmp_path / "model.credentials.json"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_health_and_empty_contract():
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json() == {
            "status": "ok",
            "app": "smell",
            "version": "0.1.0",
        }
        assert client.get("/api/v1/events").json() == {"items": [], "total": 0, "mode": "scaffold"}


@pytest.mark.parametrize(
    "body", [{"text": "   "}, {"text": "a" * 20_001}, {"text": "x", "mode": "unknown"}]
)
def test_invalid_preview_is_rejected(body):
    with TestClient(app) as client:
        assert client.post("/api/v1/analysis/preview", json=body).status_code == 422


def test_demo_runs_real_graph_without_model_calls(monkeypatch):
    def forbid_model(*args, **kwargs):
        raise AssertionError("demo must never initialize a paid model")

    monkeypatch.setattr("smell.workflow.init_chat_model", forbid_model)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/analysis/preview",
            json={"text": "  example market message  ", "source": "test"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["mode"] == "demo"
        assert body["workflow"] == ["normalize", "langchain_demo", "structured_output"]
        assert body["persisted"] is False
        assert body["model"] is None
        assert body["content"]["source_status"] == "unverified"


def test_live_analysis_requires_explicit_configuration():
    with TestClient(app) as client:
        response = client.post("/api/v1/analysis/preview", json={"text": "example", "mode": "live"})
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "model_not_configured"


def test_system_does_not_expose_secrets(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", "private-test-key")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://private-user:secret@localhost/smell")
    with TestClient(app) as client:
        response = client.get("/api/v1/system")
        assert response.status_code == 200
        assert "private-test-key" not in response.text
        assert "private-user" not in response.text
        assert response.json()["integrations"]["postgresql"] == "configured_unverified"


def test_blank_optional_env_values_do_not_break_startup(monkeypatch):
    for name in ("TG_API_ID", "TG_API_HASH", "DATABASE_URL", "MODEL_API_KEY", "MODEL_BASE_URL"):
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.tg_api_id is None
    assert settings.database_url is None
    assert settings.live_model_configured is False
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200


def test_messages_fail_honestly_without_database():
    with TestClient(app) as client:
        response = client.get("/api/v1/messages")
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "database_unavailable"


@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=101", "before_id=-1", "chat_id=999999999999999999999", "ad_filter=invalid"],
)
def test_message_queries_are_bounded(query):
    with TestClient(app) as client:
        assert client.get(f"/api/v1/messages?{query}").status_code == 422
