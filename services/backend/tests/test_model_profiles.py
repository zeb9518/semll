import asyncio
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from smell.config import Settings
from smell.model_profiles import ModelProfilesStore, ProfileInput, router
from smell.model_settings import (
    ModelPingResponse,
    ModelSettingsError,
    ModelSettingsStore,
    ModelValues,
)

HEADERS = {"X-Smell-Request": "1", "Origin": "http://localhost:3000"}


@pytest.fixture
def profiles(tmp_path):
    settings = Settings(
        _env_file=None,
        model_settings_path=str(tmp_path / "ai" / "model.credentials.json"),
        model_name=None,
        model_base_url=None,
        model_api_key=None,
        enable_live_model=False,
    )
    legacy = ModelSettingsStore(settings)
    legacy._write(
        ModelValues(
            model_name="model-a",
            api_key=SecretStr("synthetic-key-a"),
            enabled=True,
        )
    )
    store = ModelProfilesStore(settings)
    store.initialize()
    return store


def body(**updates):
    return ProfileInput(name="测试模型", model_name="model-a", base_url="", enabled=True, **updates)


def test_legacy_migration_is_private_stable_and_does_not_change_original(profiles):
    before = profiles.legacy.path.read_bytes()
    first = profiles.current()
    assert first.default_profile_id == "legacy"
    assert first.items[0].api_key_configured
    assert "synthetic-key" not in first.model_dump_json()
    version = first.items[0].credential_version
    assert len(version) == 32
    profiles.initialize()
    assert profiles.current().items[0].credential_version == version
    assert profiles.legacy.path.read_bytes() == before
    assert stat.S_IMODE(profiles.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(profiles.path.parent.stat().st_mode) == 0o700
    assert profiles.resolve(None).values.api_key.get_secret_value() == "synthetic-key-a"


async def test_version_changes_only_when_actual_key_or_endpoint_changes(profiles):
    first = profiles.current().items[0]
    kept = await profiles.save(body(), "legacy")
    assert kept.credential_version == first.credential_version
    same = await profiles.save(body(api_key=" synthetic-key-a "), "legacy")
    assert same.credential_version == first.credential_version
    updated = await profiles.save(body(api_key="synthetic-key-b"), "legacy")
    assert updated.credential_version != first.credential_version
    assert "synthetic-key" not in updated.model_dump_json()
    assert profiles.resolve("legacy").values.api_key.get_secret_value() == "synthetic-key-b"
    changed_model = ProfileInput(
        name="改名",
        model_name="model-b",
        base_url="https://api.openai.com/v1",
        enabled=False,
    )
    renamed = await profiles.save(changed_model, "legacy")
    assert renamed.credential_version == updated.credential_version
    with pytest.raises(ModelSettingsError) as blocked:
        await profiles.save(
            changed_model.model_copy(update={"base_url": "https://other.invalid/v1"}), "legacy"
        )
    assert blocked.value.code == "api_key_confirmation_required"
    assert profiles.current().items[0].base_url == "https://api.openai.com/v1"
    switched = await profiles.save(
        changed_model.model_copy(
            update={"base_url": "https://other.invalid/v1", "api_key": SecretStr("synthetic-key-b")}
        ),
        "legacy",
    )
    assert switched.credential_version != renamed.credential_version


async def test_multiple_saves_do_not_lose_profiles_and_deletion_never_revives_legacy(profiles):
    created = await asyncio.gather(
        *[profiles.save(body(api_key=f"synthetic-key-{number}")) for number in range(4)]
    )
    assert len(profiles.current().items) == 5
    assert len({item.id for item in created}) == 4
    assert profiles.resolve(created[2].id).values.api_key.get_secret_value() == "synthetic-key-2"
    for item in profiles.current().items[:-1]:
        await profiles.delete(item.id)
    profiles.initialize()
    assert [item.id for item in profiles.current().items] == [created[-1].id]
    assert profiles.legacy.read().key_present
    assert profiles.resolve(None).values.configured


def test_readonly_worker_needs_no_chmod_or_fallback(profiles, monkeypatch):
    def cannot_write(*args, **kwargs):
        raise OSError("Read-only file system")

    monkeypatch.setattr(Path, "chmod", cannot_write)
    assert profiles.resolve("legacy").values.configured
    profiles.path.write_text("broken")
    with pytest.raises(ModelSettingsError) as failed:
        profiles.resolve("legacy")
    assert failed.value.code == "model_profiles_unavailable"


async def test_ping_uses_selected_snapshot_and_shared_singleflight_lock(profiles, monkeypatch):
    selected = await profiles.save(
        ProfileInput(
            name="第二模型",
            model_name="model-b",
            base_url="https://other.invalid/v1",
            api_key="synthetic-key-b",
            enabled=False,
        )
    )
    seen = []

    async def fake_probe(self):
        values = self.read()
        seen.append(values.model_name)
        assert values.api_key.get_secret_value() == "synthetic-key-b"
        return ModelPingResponse(model_name=values.model_name, latency_ms=1)

    with monkeypatch.context() as context:
        context.setattr(ModelSettingsStore, "ping", fake_probe)
        result = await profiles.ping(selected.id)
    assert result.model_name == "model-b" and seen == ["model-b"]
    await profiles.ping_lock.acquire()
    try:
        with pytest.raises(ModelSettingsError) as locked:
            await profiles.ping("legacy")
        assert locked.value.code == "model_ping_in_progress"
    finally:
        profiles.ping_lock.release()


@pytest.fixture
def profile_client(profiles):
    app = FastAPI()
    app.include_router(router)
    app.state.telegram = SimpleNamespace(
        settings=SimpleNamespace(cors_origins=["http://localhost:3000"])
    )
    app.state.model_profiles = profiles
    app.state.analysis = SimpleNamespace(
        preferences=AsyncMock(
            return_value={
                "enabled": True,
                "normal_profile_id": None,
                "urgent_profile_id": None,
            }
        )
    )
    with TestClient(app) as client:
        yield client, app


def test_public_list_and_mutation_guardrails(profile_client):
    client, _ = profile_client
    response = client.get("/api/v1/settings/models")
    assert response.status_code == 200
    assert "synthetic-key" not in response.text
    assert client.post("/api/v1/settings/models", json={}).status_code == 403
    response = client.post(
        "/api/v1/settings/models", json={"api_key": "never-echo-secret"}, headers=HEADERS
    )
    assert response.status_code == 422
    assert "never-echo-secret" not in response.text
    assert (
        client.post("/api/v1/settings/models/legacy/ping", json={}, headers=HEADERS).status_code
        == 422
    )
    assert client.post("/api/v1/settings/models/invalid/ping", headers=HEADERS).status_code == 422


def test_deleting_active_profile_requires_switch_or_pause(profile_client, profiles):
    client, app = profile_client
    response = client.post("/api/v1/settings/models/legacy/delete", headers=HEADERS)
    assert response.status_code == 409
    assert profiles.resolve("legacy").values.key_present
    app.state.analysis.preferences.return_value["enabled"] = False
    response = client.post("/api/v1/settings/models/legacy/delete", headers=HEADERS)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "last_model_profile"
    added = client.post(
        "/api/v1/settings/models",
        json={"name": "备用账号", "model_name": "", "base_url": "", "enabled": False},
        headers=HEADERS,
    )
    assert added.status_code == 200
    assert client.post("/api/v1/settings/models/legacy/delete", headers=HEADERS).status_code == 200
    assert len(client.get("/api/v1/settings/models").json()["items"]) == 1


def test_corrupt_profile_configuration_does_not_block_original_ingestion(profiles, monkeypatch):
    from smell.main import app

    profiles.path.write_text("broken private configuration")
    settings = profiles.settings.model_copy(
        update={
            "database_url": None,
            "redis_url": None,
            "tg_api_id": None,
            "tg_api_hash": None,
        }
    )
    telegram = SimpleNamespace(start=AsyncMock(), close=AsyncMock(), settings=settings)
    monkeypatch.setattr("smell.main.get_settings", lambda: settings)
    monkeypatch.setattr("smell.main.TelegramManager", lambda *args: telegram)
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        response = client.get("/api/v1/settings/models")
        assert response.status_code == 503
        assert "broken private configuration" not in response.text
        telegram.start.assert_awaited_once()
    telegram.close.assert_awaited_once()


async def test_concurrent_deletions_preserve_last_profile(profiles):
    second = await profiles.save(body(api_key="synthetic-key-b"))
    results = await asyncio.gather(
        profiles.delete("legacy"), profiles.delete(second.id), return_exceptions=True
    )
    assert sum(result is None for result in results) == 1
    errors = [result for result in results if isinstance(result, ModelSettingsError)]
    assert len(errors) == 1 and errors[0].code == "last_model_profile"
    before = profiles.path.read_bytes()
    with pytest.raises(ModelSettingsError) as blocked:
        await profiles.delete(profiles.current().items[0].id)
    assert blocked.value.status == 409
    assert profiles.path.read_bytes() == before
