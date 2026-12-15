"""HTTP validation and local-write boundaries; no database, Telegram or model calls."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from smell.analysis.api import router
from smell.repository import RepositoryUnavailable

HEADERS = {"X-Smell-Request": "1", "Origin": "http://localhost:3000"}
PREFERENCES = {"enabled": True, "daily_token_budget": 30_000, "notifications_enabled": True}


@pytest.fixture
def route_client():
    app = FastAPI()
    app.include_router(router)
    store = SimpleNamespace(
        backfill=AsyncMock(
            return_value={
                "scanned": 1,
                "queued": 1,
                "duplicates": 0,
                "already_linked": 0,
                "filtered": 0,
                "next_cursor": None,
                "has_more": False,
            }
        ),
        preferences=AsyncMock(return_value=PREFERENCES),
        save_preferences=AsyncMock(return_value=PREFERENCES),
        events=AsyncMock(return_value={"items": [], "total": 0, "next_cursor": None}),
        event=AsyncMock(
            return_value={"id": "9007199254740993", "status": "failed", "urgency": "normal"}
        ),
        retry=AsyncMock(return_value={"id": "9007199254740993", "status": "pending"}),
        usage=AsyncMock(return_value={"budget_tokens": 30_000, "consumed_tokens": 0}),
        status=AsyncMock(return_value={"enabled": True, "worker_state": "running"}),
        notifications=AsyncMock(return_value={"items": [], "unread_count": 0, "next_cursor": None}),
        read_all_notifications=AsyncMock(
            return_value={"updated": 3, "read_at": "2026-12-09T00:00:00Z"}
        ),
        read_notification=AsyncMock(return_value={"id": "1", "read_at": "2026-12-08T12:00:00Z"}),
    )
    values = SimpleNamespace(enabled=True, configured=True)
    app.state.telegram = SimpleNamespace(
        settings=SimpleNamespace(cors_origins=["http://localhost:3000"])
    )
    app.state.analysis = store
    app.state.model_settings = SimpleNamespace(read=lambda: values)
    app.state.model_profiles = SimpleNamespace(
        resolve=lambda profile_id: SimpleNamespace(
            profile_id=profile_id or "legacy", credential_version="test-version", values=values
        )
    )
    with TestClient(app) as client:
        yield client, store, values


@pytest.mark.parametrize(
    "path,body,operation",
    [
        ("/settings/analysis", PREFERENCES, "save_preferences"),
        ("/analysis/events/1/retry", None, "retry"),
        ("/analysis/notifications/1/read", None, "read_notification"),
        ("/analysis/notifications/read-all", None, "read_all_notifications"),
        ("/analysis/backfill", {}, "backfill"),
    ],
)
def test_writes_require_local_header_and_trusted_origin(route_client, path, body, operation):
    client, store, _ = route_client
    response = client.post(f"/api/v1{path}", json=body)
    assert response.status_code == 403
    response = client.post(
        f"/api/v1{path}",
        json=body,
        headers={"X-Smell-Request": "1", "Origin": "https://untrusted.example"},
    )
    assert response.status_code == 403
    getattr(store, operation).assert_not_awaited()


@pytest.mark.parametrize(
    "change",
    [
        {"enabled": "true"},
        {"notifications_enabled": 1},
        {"daily_token_budget": True},
        {"daily_token_budget": "30000"},
        {"daily_token_budget": 30000.5},
        {"daily_token_budget": 999},
        {"daily_token_budget": 1_000_001},
        {"api_key": "never-echo-this-secret"},
    ],
)
def test_budget_and_switches_are_strict_and_inputs_not_echoed(route_client, change):
    client, store, _ = route_client
    response = client.post(
        "/api/v1/settings/analysis", json={**PREFERENCES, **change}, headers=HEADERS
    )
    assert response.status_code == 422
    assert "never-echo-this-secret" not in response.text
    store.save_preferences.assert_not_awaited()


def test_settings_save_only_persists_explicit_valid_fields(route_client):
    client, store, _ = route_client
    response = client.post("/api/v1/settings/analysis", json=PREFERENCES, headers=HEADERS)
    assert response.status_code == 200
    store.save_preferences.assert_awaited_once_with(
        **PREFERENCES,
        normal_profile_id=None,
        urgent_profile_id=None,
        screening_enabled=False,
        screening_profile_id=None,
    )
    store.retry.assert_not_awaited()


@pytest.mark.parametrize("suffix", ["0", "-1", "9223372036854775808", "invalid"])
@pytest.mark.parametrize("route", ["events", "notifications"])
def test_mutation_ids_have_database_bounds(route_client, suffix, route):
    client, store, _ = route_client
    action = "retry" if route == "events" else "read"
    response = client.post(f"/api/v1/analysis/{route}/{suffix}/{action}", headers=HEADERS)
    assert response.status_code == 422
    store.retry.assert_not_awaited()
    store.read_notification.assert_not_awaited()


@pytest.mark.parametrize(
    "path",
    [
        "/analysis/events?limit=0",
        "/analysis/events?limit=101",
        "/analysis/events?status=invalid",
        "/analysis/events?urgency=invalid",
        "/analysis/events?cursor=9223372036854775808",
        "/analysis/notifications?after_id=-1",
    ],
)
def test_invalid_query_does_not_reach_database(route_client, path):
    client, store, _ = route_client
    assert client.get(f"/api/v1{path}").status_code == 422
    store.events.assert_not_awaited()
    store.notifications.assert_not_awaited()


def test_retry_requires_ready_model_and_rejects_inapplicable_state(route_client):
    client, store, values = route_client
    values.enabled = False
    response = client.post("/api/v1/analysis/events/1/retry", headers=HEADERS)
    assert response.status_code == 409
    store.retry.assert_not_awaited()
    values.enabled = True
    store.retry.side_effect = ValueError("此事件当前不能重试。")
    response = client.post("/api/v1/analysis/events/1/retry", headers=HEADERS)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "event_retry_unavailable"


def test_database_failure_has_safe_message(route_client):
    client, store, _ = route_client
    store.usage.side_effect = RepositoryUnavailable("postgres://secret-credentials")
    response = client.get("/api/v1/analysis/usage")
    assert response.status_code == 503
    assert "secret-credentials" not in response.text
    assert response.json()["detail"]["code"] == "analysis_database_unavailable"


@pytest.mark.parametrize(
    "body",
    [
        {"hours": True},
        {"hours": 24.0},
        {"hours": "168"},
        {"hours": 25},
        {"cursor": 123},
        {"cursor": "0"},
        {"cursor": "-1"},
        {"cursor": "01"},
        {"cursor": "9223372036854775808"},
        {"cursor": "1.5"},
        {"api_key": "private-request-key"},
    ],
)
def test_backfill_validation_is_strict_and_does_not_echo_inputs(route_client, body):
    client, store, _ = route_client
    response = client.post("/api/v1/analysis/backfill", json=body, headers=HEADERS)
    assert response.status_code == 422
    assert "private-request-key" not in response.text
    store.backfill.assert_not_awaited()


def test_backfill_defaults_and_bigint_cursor_only_check_normal_model(route_client):
    client, store, values = route_client
    choices = []
    store.preferences.return_value = {
        **PREFERENCES,
        "normal_profile_id": "normal",
        "urgent_profile_id": "unavailable-urgent",
    }

    def resolve(profile_id):
        choices.append(profile_id)
        assert profile_id == "normal"
        return SimpleNamespace(values=values)

    client.app.state.model_profiles.resolve = resolve
    assert client.post("/api/v1/analysis/backfill", json={}, headers=HEADERS).status_code == 200
    store.backfill.assert_awaited_with(hours=168, cursor=None)
    response = client.post(
        "/api/v1/analysis/backfill",
        json={"hours": None, "cursor": "9007199254740993"},
        headers=HEADERS,
    )
    assert response.status_code == 200
    store.backfill.assert_awaited_with(hours=None, cursor=9007199254740993)
    assert choices == ["normal", "normal"]
    store.usage.assert_not_awaited()  # Budget enforcement happens in the scheduler reservation.


def test_backfill_requires_analysis_and_normal_model_and_rechecks_store_lock(route_client):
    client, store, values = route_client
    store.preferences.return_value = {**PREFERENCES, "enabled": False}
    response = client.post("/api/v1/analysis/backfill", json={}, headers=HEADERS)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "analysis_not_enabled"
    store.preferences.return_value = PREFERENCES
    values.enabled = False
    response = client.post("/api/v1/analysis/backfill", json={}, headers=HEADERS)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "model_not_enabled"
    store.backfill.assert_not_awaited()
    values.enabled = True
    store.backfill.side_effect = ValueError("private-lock-race")
    response = client.post("/api/v1/analysis/backfill", json={}, headers=HEADERS)
    assert response.status_code == 409 and "private-lock-race" not in response.text


def test_detail_preserves_64_bit_id_and_missing_records_are_404(route_client):
    client, store, _ = route_client
    response = client.get("/api/v1/analysis/events/9007199254740993")
    assert response.status_code == 200
    assert response.json()["id"] == "9007199254740993"
    store.event.return_value = None
    assert client.get("/api/v1/analysis/events/1").status_code == 404
    store.read_notification.return_value = None
    assert client.post("/api/v1/analysis/notifications/1/read", headers=HEADERS).status_code == 404


def test_mark_all_notifications_read(route_client):
    client, store, _ = route_client
    response = client.post("/api/v1/analysis/notifications/read-all", headers=HEADERS)
    assert response.status_code == 200 and response.json()["updated"] == 3
    store.read_all_notifications.assert_awaited_once_with()
