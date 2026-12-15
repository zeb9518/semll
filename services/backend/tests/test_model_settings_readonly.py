"""The analysis worker can read private credentials from a read-only volume."""

from pathlib import Path

import pytest

from smell.config import Settings
from smell.model_settings import ModelSettingsError, ModelSettingsStore


def test_private_credentials_need_no_write_on_read_only_mount(tmp_path, monkeypatch):
    path = tmp_path / "model.credentials.json"
    path.write_text(
        '{"model_name":"test-model","base_url":"","api_key":"fake-key","enabled":true,"version":1}'
    )
    path.chmod(0o600)

    def read_only(*args, **kwargs):
        raise OSError("Read-only file system")

    monkeypatch.setattr(Path, "chmod", read_only)
    store = ModelSettingsStore(Settings(_env_file=None, model_settings_path=str(path)))
    assert store.read().model_name == "test-model"


def test_permissive_credentials_fail_closed_if_permissions_cannot_be_repaired(
    tmp_path, monkeypatch
):
    path = tmp_path / "model.credentials.json"
    path.write_text('{"model_name":"test-model"}')
    path.chmod(0o644)

    def read_only(*args, **kwargs):
        raise OSError("Read-only file system")

    monkeypatch.setattr(Path, "chmod", read_only)
    store = ModelSettingsStore(Settings(_env_file=None, model_settings_path=str(path)))
    with pytest.raises(ModelSettingsError, match="无法读取 AI 配置"):
        store.read()
