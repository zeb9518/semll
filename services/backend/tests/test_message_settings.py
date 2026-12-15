from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from smell.message_settings import router
from smell.messages import router as messages_router
from smell.repository import RepositoryUnavailable

HEADERS = {"X-Smell-Request": "1", "Origin": "http://localhost:3000"}
DEFAULTS = {"filter_ads": True, "refresh_interval_seconds": 20}


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router)
    app.include_router(messages_router)
    app.state.telegram = SimpleNamespace(
        settings=SimpleNamespace(cors_origins=["http://localhost:3000"])
    )
    app.state.repository = SimpleNamespace(
        get_message_preferences=AsyncMock(return_value=DEFAULTS),
        save_message_preferences=AsyncMock(side_effect=lambda **values: values),
        messages=AsyncMock(return_value={"items": [], "ad_filter": "all"}),
    )
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        yield client


@pytest.mark.parametrize("interval", [0, 5, 20, 3600])
def test_read_and_save_valid_message_settings(client, interval):
    assert client.get("/api/v1/settings/messages").json() == DEFAULTS
    client.app.state.repository.save_message_preferences.assert_not_awaited()
    body = {"filter_ads": False, "refresh_interval_seconds": interval}
    response = client.post("/api/v1/settings/messages", json=body, headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == body
    client.app.state.repository.save_message_preferences.assert_awaited_once_with(**body)


@pytest.mark.parametrize("interval", [-1, 1, 4, 5.0, 5.5, True, "20", 3601, None])
def test_invalid_refresh_intervals_do_not_write_or_echo_input(client, interval):
    response = client.post(
        "/api/v1/settings/messages",
        json={**DEFAULTS, "refresh_interval_seconds": interval},
        headers=HEADERS,
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "validation_error"
    assert "input" not in response.text
    client.app.state.repository.save_message_preferences.assert_not_awaited()


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Smell-Request": "1", "Origin": "https://untrusted.example"}],
)
def test_message_mutations_require_local_intent_and_allowed_origin(client, headers):
    response = client.post("/api/v1/settings/messages", json=DEFAULTS, headers=headers)
    assert response.status_code == 403
    client.app.state.repository.save_message_preferences.assert_not_awaited()


@pytest.mark.parametrize("method", ["get", "post"])
def test_missing_or_failed_database_returns_safe_503(client, method):
    repository = client.app.state.repository
    repository.get_message_preferences.side_effect = RepositoryUnavailable("internal database URL")
    repository.save_message_preferences.side_effect = SQLAlchemyError("internal database URL")
    response = (
        client.get("/api/v1/settings/messages")
        if method == "get"
        else client.post("/api/v1/settings/messages", json=DEFAULTS, headers=HEADERS)
    )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "database_unavailable"
    assert "internal database URL" not in response.text


def test_messages_preserves_omitted_filter_for_repository_preference_resolution(client):
    assert client.get("/api/v1/messages?limit=1").status_code == 200
    client.app.state.repository.messages.assert_awaited_with(
        limit=1, before_id=None, chat_id=None, ad_filter=None
    )
    assert client.get("/api/v1/messages?ad_filter=only").status_code == 200
    client.app.state.repository.messages.assert_awaited_with(
        limit=50, before_id=None, chat_id=None, ad_filter="only"
    )
