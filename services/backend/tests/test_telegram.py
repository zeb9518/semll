import json
import stat
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from telethon import errors

from smell.config import Settings
from smell.telegram import SessionLock, TelegramFailure, TelegramManager, router


class FakeRepository:
    def __init__(self):
        self.configured = True
        self.rows = {}
        self.disable_calls = 0

    async def enabled_chat_ids(self):
        return {key for key, row in self.rows.items() if row["enabled"]}

    async def disable_all_sources(self):
        self.disable_calls += 1
        for row in self.rows.values():
            row["enabled"] = False

    async def upsert_source(self, chat_id, title, username, kind, enabled):
        self.rows[chat_id] = {
            "chat_id": str(chat_id),
            "title": title,
            "username": username,
            "kind": kind,
            "enabled": enabled,
            "message_count": 0,
            "latest_message_at": None,
        }
        return self.rows[chat_id]

    async def set_source_enabled(self, chat_id, enabled):
        if chat_id not in self.rows:
            return None
        self.rows[chat_id]["enabled"] = enabled
        return self.rows[chat_id]

    async def list_sources(self):
        return list(self.rows.values())


class FakeClient:
    def __init__(self):
        self.connected = False
        self.authorized = False
        self.handlers = []
        self.send_code_request = AsyncMock(
            return_value=SimpleNamespace(phone_code_hash="server-only-hash")
        )
        self.sign_in = AsyncMock()
        self.get_me = AsyncMock(
            return_value=SimpleNamespace(
                id=77, first_name="Test", last_name="User", username="tester"
            )
        )
        self.log_out = AsyncMock()
        self.get_dialogs = AsyncMock(
            return_value=[
                SimpleNamespace(
                    id=-1001,
                    name="Channel",
                    is_group=False,
                    is_channel=True,
                    entity=SimpleNamespace(username="channel"),
                ),
                SimpleNamespace(
                    id=13,
                    name="Private friend",
                    is_group=False,
                    is_channel=False,
                    entity=SimpleNamespace(username="friend"),
                ),
            ]
        )

    def add_event_handler(self, handler, event):
        self.handlers.append(handler)

    def is_connected(self):
        return self.connected

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def is_user_authorized(self):
        return self.authorized


@pytest.fixture
def components(tmp_path):
    client = FakeClient()
    repository = FakeRepository()
    settings = Settings(
        _env_file=None,
        tg_session_path=str(tmp_path / "private" / "account"),
        database_url=None,
        redis_url=None,
        tg_api_id=None,
        tg_api_hash=None,
    )
    manager = TelegramManager(settings, repository, client_factory=lambda *a, **kw: client)
    yield manager, client, repository
    manager.session_lock.release()


async def configure(manager):
    await manager.configure(12345, "a" * 32)


async def test_login_2fa_keeps_challenge_in_memory_and_private_files(components):
    manager, client, repo = components
    await configure(manager)
    result = await manager.send_code("+8613800000000")
    assert result["state"] == "code_required"
    client.sign_in.side_effect = [errors.SessionPasswordNeededError(None), None]
    assert (await manager.verify_code("67890"))["state"] == "password_required"
    result = await manager.verify_password("private-2fa-password")
    assert result["state"] == "connected"
    assert result["user"]["id"] == "77"
    assert repo.disable_calls == 1
    assert manager.phone is None and manager.phone_code_hash is None
    files = list(manager.base.parent.iterdir())
    persisted = "".join(path.read_text() for path in files if path.suffix in {".json", ".lock"})
    for private in ["+8613800000000", "67890", "private-2fa-password", "server-only-hash"]:
        assert private not in persisted
        assert private not in json.dumps(result)
    for path in files:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(manager.base.parent.stat().st_mode) == 0o700
    await manager.close()


async def test_invalid_code_and_expiry_allow_retry_without_leaking_inputs(components):
    manager, client, _ = components
    await configure(manager)
    await manager.send_code("+8613800000000")
    client.sign_in.side_effect = errors.PhoneCodeInvalidError(None)
    with pytest.raises(TelegramFailure) as invalid:
        await manager.verify_code("secret-code")
    assert invalid.value.code == "code_invalid"
    assert "secret-code" not in invalid.value.message
    assert manager.state == "code_required"
    manager.challenge_deadline = time.monotonic() - 1
    with pytest.raises(TelegramFailure) as expired:
        await manager.verify_code("12345")
    assert expired.value.code == "code_expired"
    assert manager.phone_code_hash is None
    await manager.close()


async def test_flood_wait_is_bounded_and_next_request_respects_cooldown(components):
    manager, client, _ = components
    await configure(manager)
    client.send_code_request.side_effect = errors.FloodWaitError(None, 30)
    for _ in range(2):
        with pytest.raises(TelegramFailure) as error:
            await manager.send_code("+8613800000000")
        assert error.value.status == 429
        assert error.value.retry_after >= 29
    assert client.send_code_request.await_count == 1
    await manager.close()


async def test_dialogs_exclude_private_chats_and_source_is_server_validated(components):
    manager, client, repo = components
    await configure(manager)
    await manager.send_code("+8613800000000")
    await manager.verify_code("12345")
    result = await manager.dialogs(None)
    assert [item["chat_id"] for item in result["items"]] == ["-1001"]
    with pytest.raises(TelegramFailure) as error:
        await manager.save_source(13, True)
    assert error.value.status == 403
    saved = await manager.save_source(-1001, True)
    assert saved["title"] == "Channel"
    assert -1001 in manager.enabled_ids
    await manager.logout()
    assert manager.user is None and manager.phone_code_hash is None
    assert not repo.rows[-1001]["enabled"]
    assert not manager.enabled_ids
    client.log_out.assert_awaited_once()


async def test_only_enabled_messages_and_edits_are_queued(components):
    manager, client, _ = components
    manager.state = "connected"
    manager.sources_ready = True
    manager.enabled_ids = {-1001}
    manager.source_titles = {-1001: "Test financial channel"}
    manager.settings.redis_url = "redis://unused-in-mock"
    manager.redis = SimpleNamespace(xadd=AsyncMock(), aclose=AsyncMock())
    now = datetime.now(UTC)
    event = SimpleNamespace(
        chat_id=-1001,
        id=9,
        raw_text="Original text",
        date=now,
        message=SimpleNamespace(edit_date=now),
    )
    await manager._publish(event)
    payload = json.loads(manager.redis.xadd.call_args.args[1]["message"])
    assert payload["chat_id"] == -1001
    assert payload["source"] == "Test financial channel"
    assert payload["revision"] == now.isoformat()
    event.chat_id = -1002
    await manager._publish(event)
    assert manager.redis.xadd.await_count == 1


def test_session_lock_excludes_second_owner(tmp_path):
    path = str(tmp_path / "private" / "shared")
    first, second = SessionLock(path), SessionLock(path + ".session")
    first.acquire()
    with pytest.raises(TelegramFailure) as error:
        second.acquire()
    assert error.value.code == "session_in_use"
    first.release()
    second.acquire()
    second.release()


def test_csrf_checks_and_validation_never_echo_login_secrets(components):
    manager, _, _ = components
    app = FastAPI()
    app.state.telegram = manager
    app.include_router(router)
    with TestClient(app) as client:
        body = {"api_id": 1, "api_hash": "private-short-hash"}
        assert client.post("/api/v1/telegram/config", json=body).status_code == 403
        rejected = client.post(
            "/api/v1/telegram/config",
            json=body,
            headers={"X-Smell-Request": "1", "Origin": "https://attacker.invalid"},
        )
        assert rejected.status_code == 403
        invalid = client.post(
            "/api/v1/telegram/config",
            json=body,
            headers={"X-Smell-Request": "1", "Origin": "http://localhost:3000"},
        )
        assert invalid.status_code == 422
        assert "private-short-hash" not in invalid.text
        assert "input" not in invalid.text


async def test_short_disconnect_status_poll_does_not_disable_recovered_ingestion(components):
    manager, client, _ = components
    manager.client = client
    manager.state = "connected"
    manager.sources_ready = True
    manager.enabled_ids = {-1001}
    assert manager.status()["state"] == "disconnected"
    assert manager.state == "connected"
    client.connected = True
    assert manager.status()["state"] == "connected"
    assert manager.status()["collector"]["state"] == "listening"


async def test_cancel_login_succeeds_without_database_or_remote_logout(components):
    manager, client, repo = components
    await configure(manager)
    await manager.send_code("+8613800000000")
    repo.disable_all_sources = AsyncMock(side_effect=RuntimeError("private-db-error"))
    result = await manager.logout()
    assert result["state"] == "disconnected"
    assert manager.phone is None and manager.phone_code_hash is None
    client.log_out.assert_not_awaited()
    assert "private-db-error" not in json.dumps(result)


async def test_saved_credentials_override_bootstrap_environment(components):
    manager, client, repo = components
    await configure(manager)
    manager.settings.tg_api_id = 999
    manager.settings.tg_api_hash = SecretStr("b" * 32)
    reloaded = TelegramManager(manager.settings, repo, client_factory=lambda *a, **kw: client)
    assert reloaded.api_id == 12345
    assert reloaded.api_hash == "a" * 32
    await manager.close()


async def test_status_expiration_and_request_timeout_are_recoverable(components):
    manager, client, _ = components
    await configure(manager)
    await manager.send_code("+8613800000000")
    manager.challenge_deadline = time.monotonic() - 1
    assert manager.status()["state"] == "disconnected"
    assert manager.phone is None and manager.phone_code_hash is None
    client.connected = False
    client.connect = AsyncMock(side_effect=TimeoutError("private-connection-details"))
    with pytest.raises(TelegramFailure) as error:
        await manager.reconnect()
    assert error.value.code == "telegram_unreachable"
    assert "private-connection-details" not in error.value.message
    await manager.close()


async def test_worker_heartbeat_is_reported_and_recovery_clears_error(components):
    manager, client, _ = components
    manager.client = client
    client.connected = True
    manager.state = "connected"
    manager.sources_ready = True
    manager.enabled_ids = {-1001}
    manager.redis = SimpleNamespace(get=AsyncMock(side_effect=[None, "running"]))
    assert (await manager.report_status())["collector"]["state"] == "error"
    assert (await manager.report_status())["collector"]["state"] == "listening"


async def test_account_switch_database_recovery_resets_old_sources_before_new_enable(components):
    manager, client, repo = components
    await configure(manager)
    manager.account_id = "old-account"
    await repo.upsert_source(-9000, "Old account source", None, "group", True)
    original_disable = repo.disable_all_sources
    repo.disable_all_sources = AsyncMock(side_effect=RuntimeError("database unavailable"))
    await manager.send_code("+8613800000000")
    await manager.verify_code("12345")
    assert manager.state == "connected" and not manager.sources_ready
    repo.disable_all_sources = original_disable
    saved = await manager.save_source(-1001, True)
    assert saved["enabled"] is True
    assert repo.rows[-1001]["enabled"] is True
    assert repo.rows[-9000]["enabled"] is False
    assert manager.enabled_ids == {-1001}
    await manager.close()
