"""Private model profiles, explicit connection tests and opaque key-version identities.

The API initializes this file from the old single configuration once. Workers only
read it. Changing a key never deletes its historical usage or resets global budgets.
"""

import asyncio
import contextlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi import Path as PathParameter
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, field_validator
from sqlalchemy.exc import SQLAlchemyError

from smell.config import Settings
from smell.model_settings import (
    ModelPingResponse,
    ModelSettingsError,
    ModelSettingsRoute,
    ModelSettingsStore,
    ModelValues,
    effective_base_url,
)
from smell.repository import RepositoryUnavailable
from smell.telegram import require_local_mutation


class ProfileInput(ModelValues):
    name: str = Field(min_length=1, max_length=80)
    model_name: str = Field(max_length=200)
    base_url: str = Field(max_length=2048)
    enabled: StrictBool

    @field_validator("name")
    @classmethod
    def nonempty_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("请输入配置名称。")
        return value


class StoredProfile(ModelValues):
    id: str = Field(pattern=r"^(legacy|[0-9a-f]{32})$")
    name: str = Field(min_length=1, max_length=80)
    credential_version: str = Field(pattern=r"^[0-9a-f]{32}$")

    def values(self) -> ModelValues:
        return ModelValues(
            model_name=self.model_name,
            base_url=self.base_url,
            api_key=self.api_key,
            enabled=self.enabled,
        )


class StoredProfiles(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    items: list[StoredProfile] = Field(default_factory=list, max_length=20)

    @field_validator("items")
    @classmethod
    def unique_ids(cls, values):
        if len({item.id for item in values}) != len(values):
            raise ValueError("duplicate profile ids")
        return values


class PublicProfile(BaseModel):
    id: str
    name: str
    model_name: str
    base_url: str
    enabled: bool
    configured: bool
    api_key_configured: bool
    credential_version: str


class ProfileList(BaseModel):
    items: list[PublicProfile]
    default_profile_id: str | None


@dataclass(frozen=True)
class ResolvedProfile:
    profile_id: str
    credential_version: str
    values: ModelValues


class _ProfileProbe(ModelSettingsStore):
    """Reuse the same bounded provider probe without touching the legacy file."""

    def __init__(self, settings: Settings, values: ModelValues, lock: asyncio.Lock):
        super().__init__(settings)
        self._values = values
        self.ping_lock = lock

    def read(self) -> ModelValues:
        return self._values


class ModelProfilesStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.legacy = ModelSettingsStore(settings)
        self.path = self.legacy.path.with_name("model-profiles.credentials.json")
        self.write_lock = asyncio.Lock()
        self.ping_lock = asyncio.Lock()

    def initialize(self) -> None:
        """Called once by the single API process; read-only workers never migrate."""
        if self.path.is_symlink():
            raise ModelSettingsError("model_profiles_unavailable", "模型配置文件不可用。")
        if self.path.exists():
            self.read()
            return
        old = self.legacy.read()
        items = []
        if old.model_name or old.key_present or old.base_url:
            items.append(
                StoredProfile(
                    **old.model_dump(exclude={"version"}),
                    id="legacy",
                    name="默认模型",
                    credential_version=uuid4().hex,
                )
            )
        self._write(StoredProfiles(items=items))

    def read(self) -> StoredProfiles:
        try:
            if self.path.is_symlink():
                raise OSError("symlinks not supported")
            if self.path.stat().st_mode & 0o777 != 0o600:
                self.path.chmod(0o600)
            return StoredProfiles.model_validate_json(self.path.read_text())
        except OSError, ValueError, TypeError:
            # No fallback: a deleted, malformed or cleared collection cannot revive old keys.
            raise ModelSettingsError(
                "model_profiles_unavailable", "无法读取模型配置，请检查配置文件与目录权限。"
            ) from None

    def _write(self, document: StoredProfiles) -> None:
        temporary: Path | None = None
        try:
            if self.path.is_symlink():
                raise OSError("symlinks not supported")
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.path.parent.chmod(0o700)
            descriptor, name = tempfile.mkstemp(prefix=".model-profiles-", dir=self.path.parent)
            temporary = Path(name)
            with os.fdopen(descriptor, "w") as file:
                os.fchmod(file.fileno(), 0o600)
                json.dump(
                    {
                        "version": 1,
                        "items": [
                            {
                                **item.model_dump(exclude={"api_key"}),
                                "api_key": item.api_key.get_secret_value()
                                if item.key_present
                                else None,
                            }
                            for item in document.items
                        ],
                    },
                    file,
                    ensure_ascii=False,
                )
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        except OSError:
            raise ModelSettingsError(
                "model_profiles_unavailable", "无法保存模型配置，请检查配置目录权限。"
            ) from None
        finally:
            if temporary:
                with contextlib.suppress(OSError):
                    temporary.unlink(missing_ok=True)

    @staticmethod
    def public(item: StoredProfile) -> PublicProfile:
        return PublicProfile(
            id=item.id,
            name=item.name,
            model_name=item.model_name,
            base_url=item.base_url,
            enabled=item.enabled,
            configured=item.configured,
            api_key_configured=item.key_present,
            credential_version=item.credential_version,
        )

    def current(self) -> ProfileList:
        items = self.read().items
        return ProfileList(
            items=[self.public(item) for item in items],
            default_profile_id=items[0].id if items else None,
        )

    def resolve(self, profile_id: str | None) -> ResolvedProfile:
        items = self.read().items
        item = (
            next((item for item in items if item.id == profile_id), None)
            if profile_id
            else (items[0] if items else None)
        )
        if item is None:
            raise ModelSettingsError("model_profile_not_found", "请选择一个有效的模型配置。", 409)
        return ResolvedProfile(item.id, item.credential_version, item.values())

    async def save(self, body: ProfileInput, profile_id: str | None = None) -> PublicProfile:
        async with self.write_lock:
            document = self.read()
            old = next((item for item in document.items if item.id == profile_id), None)
            if profile_id and old is None:
                raise ModelSettingsError("model_profile_not_found", "未找到模型配置。", 404)
            if old is None and len(document.items) >= 20:
                raise ModelSettingsError("model_profile_limit", "最多保存 20 个模型配置。", 422)
            supplied = body.api_key.get_secret_value().strip() if body.api_key else ""
            old_key = old.api_key.get_secret_value().strip() if old and old.key_present else ""
            old_url = effective_base_url(old.base_url) if old else None
            new_url = effective_base_url(body.base_url)
            if old_key and old_url != new_url and not supplied:
                raise ModelSettingsError(
                    "api_key_confirmation_required",
                    "更换 API 地址时，请重新填写对应的 API Key。",
                    422,
                )
            key = supplied or old_key
            changed = old is None or key != old_key or old_url != new_url
            item = StoredProfile(
                id=old.id if old else uuid4().hex,
                name=body.name,
                model_name=body.model_name,
                base_url=body.base_url,
                api_key=SecretStr(key) if key else None,
                enabled=body.enabled,
                credential_version=uuid4().hex if changed else old.credential_version,
            )
            if item.enabled and not item.configured:
                raise ModelSettingsError(
                    "model_configuration_incomplete", "启用模型前请填写模型名称和 API Key。", 422
                )
            document.items = (
                [item if current.id == item.id else current for current in document.items]
                if old
                else [*document.items, item]
            )
            self._write(document)
            return self.public(item)

    async def delete(self, profile_id: str) -> None:
        async with self.write_lock:
            document = self.read()
            kept = [item for item in document.items if item.id != profile_id]
            if len(kept) == len(document.items):
                raise ModelSettingsError("model_profile_not_found", "未找到模型配置。", 404)
            if not kept:
                raise ModelSettingsError(
                    "last_model_profile", "至少保留一个模型账号，不能删除最后一个账号。", 409
                )
            document.items = kept
            self._write(document)

    async def ping(self, profile_id: str) -> ModelPingResponse:
        resolved = self.resolve(profile_id)
        return await _ProfileProbe(self.settings, resolved.values, self.ping_lock).ping()


router = APIRouter(
    prefix="/api/v1/settings/models", route_class=ModelSettingsRoute, tags=["model-profiles"]
)
mutations = [Depends(require_local_mutation)]
ProfileID = Annotated[str, PathParameter(pattern=r"^(legacy|[0-9a-f]{32})$")]


@router.get("", response_model=ProfileList)
async def profiles(request: Request):
    return request.app.state.model_profiles.current()


@router.post("", response_model=PublicProfile, dependencies=mutations)
async def create_profile(body: ProfileInput, request: Request):
    return await request.app.state.model_profiles.save(body)


@router.post("/{profile_id}", response_model=PublicProfile, dependencies=mutations)
async def save_profile(profile_id: ProfileID, body: ProfileInput, request: Request):
    return await request.app.state.model_profiles.save(body, profile_id)


async def empty_body(request: Request):
    if await request.body():
        raise ModelSettingsError("model_profile_body_not_allowed", "此操作不接受请求参数。", 422)


@router.post("/{profile_id}/ping", response_model=ModelPingResponse, dependencies=mutations)
async def ping_profile(profile_id: ProfileID, request: Request):
    await empty_body(request)
    return await request.app.state.model_profiles.ping(profile_id)


@router.post("/{profile_id}/delete", dependencies=mutations)
async def delete_profile(profile_id: ProfileID, request: Request):
    await empty_body(request)
    store = request.app.state.model_profiles
    try:
        preferences = await request.app.state.analysis.preferences()
    except RepositoryUnavailable, SQLAlchemyError, OSError, TimeoutError:
        raise ModelSettingsError(
            "analysis_database_unavailable", "无法确认模型使用状态，请稍后重试。"
        ) from None
    if preferences["enabled"]:
        normal_id = preferences.get("normal_profile_id")
        urgent_id = preferences.get("urgent_profile_id") or normal_id
        active = {store.resolve(normal_id).profile_id, store.resolve(urgent_id).profile_id}
        if profile_id in active:
            raise ModelSettingsError(
                "model_profile_in_use", "该模型正在用于自动分析，请先切换模型或关闭自动分析。", 409
            )
    await store.delete(profile_id)
    return {"deleted": True}
