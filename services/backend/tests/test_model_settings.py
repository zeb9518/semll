import asyncio
import json
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from fastapi.testclient import TestClient
from langchain_core.runnables import RunnableLambda
from openai import DefaultAsyncHttpxClient
from pydantic import SecretStr

from smell.config import Settings
from smell.main import app
from smell.model_settings import ModelSettingsError, ModelSettingsInput, ModelSettingsStore
from smell.schemas import AnalysisContent

HEADERS = {"X-Smell-Request": "1", "Origin": "http://localhost:3000"}


@pytest.fixture
def settings(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=None,
        redis_url=None,
        tg_api_id=None,
        tg_api_hash=None,
        tg_session_path=str(tmp_path / "telegram" / "session"),
        model_settings_path=str(tmp_path / "ai" / "model.credentials.json"),
        model_name=None,
        model_base_url=None,
        model_api_key=None,
        enable_live_model=False,
    )
    monkeypatch.setattr("smell.main.get_settings", lambda: settings)
    return settings


@pytest.fixture
def client(settings):
    with TestClient(app) as client:
        yield client


def body(**changes):
    return {
        "model_name": "example-model",
        "base_url": "",
        "enabled": True,
        "api_key": "private-example-key",
        **changes,
    }


def test_save_redacts_key_writes_private_files_and_does_not_contact_model(
    client, settings, monkeypatch
):
    model = Mock(side_effect=AssertionError("saving must not call a provider"))
    monkeypatch.setattr("smell.workflow.init_chat_model", model)
    response = client.post("/api/v1/settings/ai", json=body(), headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {
        "model_name": "example-model",
        "base_url": "",
        "api_key_configured": True,
        "enabled": True,
        "configured": True,
    }
    assert "private-example-key" not in response.text
    assert "private-example-key" not in client.get("/api/v1/settings/ai").text
    model.assert_not_called()
    store = ModelSettingsStore(settings)
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
    assert json.loads(store.path.read_text())["api_key"] == "private-example-key"


def test_same_endpoint_blank_key_preserves_and_clear_does_not_restore_env_key(client, settings):
    settings.model_name = "env-model"
    settings.model_api_key = SecretStr("private-env-key")
    settings.enable_live_model = True
    # Environment values bootstrap only until the first write.
    assert client.get("/api/v1/settings/ai").json()["api_key_configured"] is True
    saved = client.post(
        "/api/v1/settings/ai", json=body(api_key="  ", enabled=False), headers=HEADERS
    )
    assert saved.status_code == 200
    assert saved.json()["api_key_configured"] is True
    assert saved.json()["enabled"] is False
    assert ModelSettingsStore(settings).read().api_key.get_secret_value() == "private-env-key"
    cleared = client.post("/api/v1/settings/ai/clear-key", headers=HEADERS)
    assert cleared.status_code == 200
    assert cleared.json()["api_key_configured"] is False
    assert cleared.json()["enabled"] is False
    assert ModelSettingsStore(settings).current().configured is False
    assert ModelSettingsStore(settings).read().api_key is None


@pytest.mark.parametrize("enabled", [True, False])
def test_changed_endpoint_requires_explicit_key_even_when_disabled(client, enabled):
    assert client.post("/api/v1/settings/ai", json=body(), headers=HEADERS).status_code == 200
    response = client.post(
        "/api/v1/settings/ai",
        json=body(base_url="https://different-provider.invalid/v1", api_key="", enabled=enabled),
        headers=HEADERS,
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "api_key_confirmation_required"
    assert client.get("/api/v1/settings/ai").json()["base_url"] == ""
    confirmed = client.post(
        "/api/v1/settings/ai",
        json=body(base_url="https://different-provider.invalid/v1", enabled=enabled),
        headers=HEADERS,
    )
    assert confirmed.status_code == 200


def test_default_openai_alias_and_trailing_slash_do_not_require_new_key(client):
    client.post("/api/v1/settings/ai", json=body(), headers=HEADERS)
    response = client.post(
        "/api/v1/settings/ai",
        json=body(base_url="https://api.openai.com/v1/", api_key=""),
        headers=HEADERS,
    )
    assert response.status_code == 200
    assert response.json()["base_url"] == "https://api.openai.com/v1"


@pytest.mark.parametrize(
    "base_url",
    [
        "file:///etc/private",
        "https://private-user:private-password@example.com/v1",
        "https://example.com/v1?key=private-query",
        "https://example.com/v1#private-fragment",
        "https://example.com:invalid/v1",
        "https://bad host/v1",
        "https://example.com/v1?",
    ],
)
def test_invalid_urls_never_echo_input_or_key(client, base_url):
    response = client.post("/api/v1/settings/ai", json=body(base_url=base_url), headers=HEADERS)
    assert response.status_code == 422
    for secret in [base_url, "private-example-key", "private-password", "private-query"]:
        assert secret not in response.text
    assert "input" not in response.text


def test_missing_configuration_and_local_endpoint(client):
    incomplete = client.post("/api/v1/settings/ai", json=body(api_key=""), headers=HEADERS)
    assert incomplete.status_code == 422
    disabled = client.post(
        "/api/v1/settings/ai",
        json=body(model_name="", api_key="", base_url="http://localhost:11434/v1", enabled=False),
        headers=HEADERS,
    )
    assert disabled.status_code == 200
    assert disabled.json()["configured"] is False
    enabled = client.post(
        "/api/v1/settings/ai",
        json=body(base_url="http://localhost:11434/v1", api_key="local-placeholder"),
        headers=HEADERS,
    )
    assert enabled.status_code == 200


def test_current_persisted_settings_drive_live_preview_and_disabling_takes_effect(
    client, monkeypatch
):
    adapter = Mock()
    adapter.with_structured_output.return_value = RunnableLambda(
        lambda prompt: AnalysisContent(title="Mocked provider", summary="mock result")
    )
    model = Mock(return_value=adapter)
    monkeypatch.setattr("smell.workflow.init_chat_model", model)
    client.post(
        "/api/v1/settings/ai",
        json=body(
            model_name="first-model", base_url="http://localhost:11434/v1", api_key="local-key"
        ),
        headers=HEADERS,
    )
    first = client.post("/api/v1/analysis/preview", json={"text": "example", "mode": "live"})
    assert first.status_code == 200
    assert first.json()["model"] == "first-model"
    assert model.call_args.args == ("first-model",)
    assert model.call_args.kwargs["base_url"] == "http://localhost:11434/v1"
    assert model.call_args.kwargs["api_key"] == "local-key"
    updated = client.post(
        "/api/v1/settings/ai",
        json=body(
            model_name="second-model",
            base_url="http://localhost:11434/v1",
            api_key="",
            enabled=False,
        ),
        headers=HEADERS,
    )
    assert updated.status_code == 200
    assert client.get("/api/v1/system").json()["capabilities"]["live_model_configured"] is False
    disabled = client.post("/api/v1/analysis/preview", json={"text": "example", "mode": "live"})
    assert disabled.status_code == 503
    assert disabled.json()["detail"]["code"] == "model_not_configured"
    assert model.call_count == 1
    assert client.post("/api/v1/analysis/preview", json={"text": "example"}).status_code == 200
    assert model.call_count == 1


def test_csrf_and_validation_errors_are_safe(client):
    assert client.post("/api/v1/settings/ai", json=body()).status_code == 403
    wrong_origin = {**HEADERS, "Origin": "https://attacker.invalid"}
    assert client.post("/api/v1/settings/ai", json=body(), headers=wrong_origin).status_code == 403
    invalid = client.post(
        "/api/v1/settings/ai", json=body(api_key={"secret": "do-not-echo"}), headers=HEADERS
    )
    assert invalid.status_code == 422
    assert "do-not-echo" not in invalid.text
    assert client.post("/api/v1/settings/ai/clear-key").status_code == 403


def test_corrupt_file_fails_closed_instead_of_using_environment_secret(client, settings):
    store = ModelSettingsStore(settings)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text('{"api_key":"private-corrupt-key",')
    settings.model_api_key = SecretStr("private-fallback-key")
    settings.enable_live_model = True
    response = client.get("/api/v1/settings/ai")
    assert response.status_code == 503
    assert "private-corrupt-key" not in response.text
    assert "private-fallback-key" not in response.text


async def test_reloading_store_sees_saved_values_without_mutating_global_settings(settings):
    store = ModelSettingsStore(settings)
    await store.save(ModelSettingsInput(**body()))
    reloaded = ModelSettingsStore(settings)
    assert reloaded.current().model_name == "example-model"
    assert reloaded.runtime_settings(settings).live_model_configured is True
    assert settings.model_name is None
    assert settings.model_api_key is None
    assert settings.enable_live_model is False


def test_whitespace_environment_key_cannot_enable_live_calls(client, settings):
    settings.model_name = "bootstrap-model"
    settings.model_api_key = SecretStr("   ")
    settings.enable_live_model = True
    current = client.get("/api/v1/settings/ai").json()
    assert current["api_key_configured"] is False
    assert current["configured"] is False
    assert client.get("/api/v1/system").json()["capabilities"]["live_model_configured"] is False


@pytest.mark.parametrize("target_exists", [True, False])
def test_credential_symlinks_are_rejected_without_reading_target(client, settings, target_exists):
    store = ModelSettingsStore(settings)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    target = store.path.parent / "target.json"
    if target_exists:
        target.write_text(json.dumps(body(api_key="private-symlink-key")))
    store.path.symlink_to(target)
    response = client.get("/api/v1/settings/ai")
    assert response.status_code == 503
    assert "private-symlink-key" not in response.text
    assert client.post("/api/v1/settings/ai", json=body(), headers=HEADERS).status_code == 503
    assert store.path.is_symlink()


def mock_ping_transport(monkeypatch, handler):
    monkeypatch.setattr(
        "smell.model_settings.DefaultAsyncHttpxClient",
        lambda **kwargs: DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler), **kwargs),
    )


def test_ping_calls_saved_model_with_small_budget_without_enabling_or_persisting_results(
    client, settings, monkeypatch, caplog
):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx2.Response(
            200,
            json={
                "id": "private-provider-completion",
                "object": "chat.completion",
                "created": 0,
                "model": "saved-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "private-provider-answer"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    mock_ping_transport(monkeypatch, respond)
    saved = body(
        model_name="saved-model",
        base_url="https://saved-provider.invalid/v1",
        api_key="private-saved-key",
        enabled=False,
    )
    assert client.post("/api/v1/settings/ai", json=saved, headers=HEADERS).status_code == 200
    assert requests == []  # Saving never performs the inference check.
    path = ModelSettingsStore(settings).path
    contents, modified = path.read_bytes(), path.stat().st_mtime_ns
    response = client.post("/api/v1/settings/ai/ping", headers=HEADERS)
    assert response.status_code == 200
    result = response.json()
    assert result.keys() == {"status", "model_name", "latency_ms"}
    assert result["status"] == "ok" and result["model_name"] == "saved-model"
    assert isinstance(result["latency_ms"], int) and result["latency_ms"] >= 0
    assert len(requests) == 1
    request = requests[0]
    payload = json.loads(request.content)
    assert str(request.url) == "https://saved-provider.invalid/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer private-saved-key"
    assert payload["model"] == "saved-model"
    assert payload["max_completion_tokens"] == 8
    assert payload["stream"] is False
    assert payload["messages"] == [{"role": "user", "content": "Reply only OK."}]
    assert all(value <= 10 for value in request.extensions["timeout"].values())
    assert (path.read_bytes(), path.stat().st_mtime_ns) == (contents, modified)
    assert client.get("/api/v1/settings/ai").json()["enabled"] is False
    for value in ["private-saved-key", "private-provider-answer", "private-provider-completion"]:
        assert value not in response.text and value not in caplog.text


@pytest.mark.parametrize(
    ("provider_status", "expected_status", "code"),
    [
        (401, 401, "model_authentication_failed"),
        (403, 403, "model_permission_denied"),
        (404, 404, "model_not_found"),
        (429, 429, "model_rate_limited"),
        (400, 502, "model_service_failed"),
        (500, 502, "model_service_failed"),
    ],
)
def test_ping_provider_errors_are_fixed_safe_messages_and_never_retried(
    client, monkeypatch, provider_status, expected_status, code
):
    attempts = []

    def fail(request):
        attempts.append(request)
        return httpx2.Response(
            provider_status,
            json={"error": {"message": "private-response private-example-key", "code": "secret"}},
        )

    mock_ping_transport(monkeypatch, fail)
    client.post("/api/v1/settings/ai", json=body(enabled=False), headers=HEADERS)
    response = client.post("/api/v1/settings/ai/ping", headers=HEADERS)
    assert response.status_code == expected_status
    assert response.json()["detail"]["code"] == code
    assert len(attempts) == 1
    for value in ["private-response", "private-example-key", "https://", "Reply only"]:
        assert value not in response.text
    assert client.app.state.model_settings.ping_lock.locked() is False


@pytest.mark.parametrize(
    ("failure", "expected_status", "code"),
    [
        (httpx2.ConnectError, 502, "model_connection_failed"),
        (httpx2.ReadTimeout, 504, "model_ping_timeout"),
    ],
)
def test_ping_connection_and_provider_timeout_errors(
    client, monkeypatch, failure, expected_status, code
):
    attempts = []

    def fail(request):
        attempts.append(request)
        raise failure("private-transport-error", request=request)

    mock_ping_transport(monkeypatch, fail)
    client.post("/api/v1/settings/ai", json=body(enabled=False), headers=HEADERS)
    response = client.post("/api/v1/settings/ai/ping", headers=HEADERS)
    assert response.status_code == expected_status
    assert response.json()["detail"]["code"] == code
    assert "private-transport-error" not in response.text
    assert len(attempts) == 1


def test_ping_requires_saved_config_allowed_origin_and_no_body(client, monkeypatch):
    factory = Mock(side_effect=AssertionError("no request should construct a model"))
    monkeypatch.setattr("smell.model_settings.init_chat_model", factory)
    assert client.post("/api/v1/settings/ai/ping").status_code == 403
    assert (
        client.post(
            "/api/v1/settings/ai/ping", headers={**HEADERS, "Origin": "https://untrusted.invalid"}
        ).status_code
        == 403
    )
    response = client.post("/api/v1/settings/ai/ping", headers=HEADERS)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "model_configuration_incomplete"
    client.post("/api/v1/settings/ai", json=body(enabled=False), headers=HEADERS)
    response = client.post(
        "/api/v1/settings/ai/ping", json={"api_key": "private-unsaved-key"}, headers=HEADERS
    )
    assert response.status_code == 422
    assert "private-unsaved-key" not in response.text
    factory.assert_not_called()


@pytest.mark.parametrize("missing", ["model_name", "api_key"])
def test_ping_rejects_each_incomplete_saved_configuration(client, monkeypatch, missing):
    factory = Mock(side_effect=AssertionError("incomplete configuration must not call a model"))
    monkeypatch.setattr("smell.model_settings.init_chat_model", factory)
    client.post("/api/v1/settings/ai", json=body(enabled=False, **{missing: ""}), headers=HEADERS)
    response = client.post("/api/v1/settings/ai/ping", headers=HEADERS)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "model_configuration_incomplete"
    factory.assert_not_called()


async def test_ping_disables_tracing_and_sanitizes_unexpected_adapter_failure(
    settings, monkeypatch
):
    from langsmith.run_helpers import get_tracing_context

    store = ModelSettingsStore(settings)
    await store.save(ModelSettingsInput(**body(enabled=False)))

    async def fail(*args, **kwargs):
        assert get_tracing_context()["enabled"] is False
        raise ValueError("private-adapter-response")

    factory = Mock(return_value=SimpleNamespace(ainvoke=AsyncMock(side_effect=fail)))
    monkeypatch.setattr("smell.model_settings.init_chat_model", factory)
    with pytest.raises(ModelSettingsError) as error:
        await store.ping()
    assert error.value.code == "model_service_failed"
    assert "private-adapter-response" not in str(error.value)
    assert not store.ping_lock.locked()


async def test_ping_total_deadline_and_concurrency_release_lock(settings, monkeypatch):
    store = ModelSettingsStore(settings)
    await store.save(ModelSettingsInput(**body(enabled=False)))
    started = asyncio.Event()

    async def hang(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=hang))
    factory = Mock(return_value=model)
    monkeypatch.setattr("smell.model_settings.init_chat_model", factory)
    monkeypatch.setattr("smell.model_settings.PING_TOTAL_TIMEOUT_SECONDS", 0.05)
    ping = asyncio.create_task(store.ping())
    await started.wait()
    with pytest.raises(ModelSettingsError) as busy:
        await store.ping()
    assert busy.value.code == "model_ping_in_progress"
    with pytest.raises(ModelSettingsError) as timeout:
        await ping
    assert timeout.value.code == "model_ping_timeout"
    assert not store.ping_lock.locked()
    assert factory.call_args.kwargs["max_retries"] == 0
    assert factory.call_args.kwargs["timeout"] <= 10
    assert factory.call_args.kwargs["cache"] is False
    model.ainvoke = AsyncMock(return_value=None)
    assert (await store.ping()).status == "ok"
