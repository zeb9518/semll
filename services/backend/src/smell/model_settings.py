"""Local model configuration and explicit, bounded connection checks.

The credential file is authoritative once written, including an explicitly cleared
key. Environment variables only bootstrap a configuration when the file is absent.
"""

import asyncio
import contextlib
import json
import os
import tempfile
from pathlib import Path
from time import perf_counter
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from langchain.chat_models import init_chat_model
from langsmith import tracing_context
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    DefaultAsyncHttpxClient,
    DefaultHttpxClient,
)
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from smell.config import Settings
from smell.telegram import SafeRoute, require_local_mutation

PING_PROVIDER_TIMEOUT_SECONDS = 10
PING_TOTAL_TIMEOUT_SECONDS = 15
PING_OUTPUT_TOKENS = 8


def normalize_base_url(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if any(character.isspace() or ord(character) < 32 for character in value):
        raise ValueError("invalid base URL")
    try:
        parsed = urlsplit(value)
        _ = parsed.port  # Reject malformed ports rather than deferring to the HTTP client.
    except ValueError:
        raise ValueError("invalid base URL") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or "?" in value
        or "#" in value
        or "\\" in value
    ):
        raise ValueError("invalid base URL")
    return value.rstrip("/")


def effective_base_url(value: str) -> str:
    return value.rstrip("/") or "https://api.openai.com/v1"


class ModelValues(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_name: str = Field(default="", max_length=200)
    base_url: str = Field(default="", max_length=2048)
    api_key: SecretStr | None = Field(default=None, max_length=8192)
    enabled: bool = False

    @field_validator("model_name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return value.strip()

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        return normalize_base_url(value)

    @property
    def key_present(self) -> bool:
        return bool(self.api_key and self.api_key.get_secret_value().strip())

    @property
    def configured(self) -> bool:
        return bool(self.model_name and self.key_present)


class ModelSettingsInput(ModelValues):
    model_name: str = Field(max_length=200)
    base_url: str = Field(max_length=2048)
    enabled: bool


class StoredModelSettings(ModelValues):
    version: Literal[1] = 1


class PublicModelSettings(BaseModel):
    model_name: str
    base_url: str
    api_key_configured: bool
    enabled: bool
    configured: bool


class ModelPingResponse(BaseModel):
    status: Literal["ok"] = "ok"
    model_name: str
    latency_ms: int = Field(ge=0)


class ModelSettingsError(Exception):
    def __init__(self, code: str, message: str, status: int = 503):
        self.code = code
        self.message = message
        self.status = status
        super().__init__(message)


class ModelSettingsStore:
    def __init__(self, settings: Settings):
        self.defaults = settings
        self.path = Path(settings.model_settings_path).expanduser().absolute()
        self.write_lock = asyncio.Lock()
        self.ping_lock = asyncio.Lock()

    def read(self) -> ModelValues:
        try:
            if self.path.is_symlink():
                raise OSError("credential symlinks are not supported")
            if self.path.exists():
                # A broken file must not silently resurrect an environment-provided key.
                # Analysis workers mount this directory read-only. Already-private
                # credentials need no mutation; permissive files still fail closed
                # if their permissions cannot be repaired.
                if self.path.stat().st_mode & 0o777 != 0o600:
                    self.path.chmod(0o600)
                return StoredModelSettings.model_validate_json(self.path.read_text())
            return ModelValues(
                model_name=self.defaults.model_name or "",
                base_url=self.defaults.model_base_url or "",
                api_key=self.defaults.model_api_key,
                enabled=self.defaults.enable_live_model,
            )
        except OSError, ValueError, TypeError:
            raise ModelSettingsError(
                "model_settings_unavailable", "无法读取 AI 配置，请检查本地配置文件与目录权限。"
            ) from None

    @staticmethod
    def public(values: ModelValues) -> PublicModelSettings:
        return PublicModelSettings(
            model_name=values.model_name,
            base_url=values.base_url,
            api_key_configured=values.key_present,
            enabled=values.enabled,
            configured=values.configured,
        )

    def current(self) -> PublicModelSettings:
        return self.public(self.read())

    def runtime_settings(self, base: Settings) -> Settings:
        values = self.read()
        return base.model_copy(
            update={
                "model_name": values.model_name or None,
                "model_base_url": values.base_url or None,
                "model_api_key": SecretStr(values.api_key.get_secret_value().strip())
                if values.key_present
                else None,
                "enable_live_model": values.enabled,
            }
        )

    def _write(self, values: ModelValues) -> None:
        temporary: Path | None = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.path.parent.chmod(0o700)
            descriptor, name = tempfile.mkstemp(prefix=".model-", dir=self.path.parent)
            temporary = Path(name)
            with os.fdopen(descriptor, "w") as file:
                os.fchmod(file.fileno(), 0o600)
                json.dump(
                    {
                        "version": 1,
                        "model_name": values.model_name,
                        "base_url": values.base_url,
                        "api_key": values.api_key.get_secret_value()
                        if values.key_present
                        else None,
                        "enabled": values.enabled,
                    },
                    file,
                )
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        except OSError:
            raise ModelSettingsError(
                "model_settings_unavailable", "无法保存 AI 配置，请检查本地配置目录权限。"
            ) from None
        finally:
            if temporary:
                with contextlib.suppress(OSError):
                    temporary.unlink(missing_ok=True)

    async def save(self, body: ModelSettingsInput) -> PublicModelSettings:
        async with self.write_lock:
            current = self.read()
            key = body.api_key.get_secret_value().strip() if body.api_key else ""
            if (
                not key
                and current.key_present
                and effective_base_url(body.base_url) != effective_base_url(current.base_url)
            ):
                raise ModelSettingsError(
                    "api_key_confirmation_required",
                    "更换 API 地址时，请重新填写 API Key；原 Key 不会自动用于新地址。",
                    422,
                )
            values = ModelValues(
                model_name=body.model_name,
                base_url=body.base_url,
                api_key=SecretStr(key) if key else current.api_key,
                enabled=body.enabled,
            )
            if values.enabled and not values.configured:
                raise ModelSettingsError(
                    "model_configuration_incomplete", "启用模型前，请填写模型名称和 API Key。", 422
                )
            self._write(values)
            return self.public(values)

    async def clear_key(self) -> PublicModelSettings:
        async with self.write_lock:
            current = self.read()
            values = ModelValues(
                model_name=current.model_name,
                base_url=current.base_url,
                api_key=None,
                enabled=False,
            )
            self._write(values)
            return self.public(values)

    async def ping(self) -> ModelPingResponse:
        """Check saved credentials once, independently of the analysis opt-in flag."""
        if self.ping_lock.locked():
            raise ModelSettingsError(
                "model_ping_in_progress", "连接检测正在进行，请稍后重试。", 409
            )
        async with self.ping_lock:
            values = self.read()
            if not values.configured:
                raise ModelSettingsError(
                    "model_configuration_incomplete",
                    "请先保存模型名称和 API Key，再检测连接。",
                    422,
                )
            started = perf_counter()
            try:
                async with asyncio.timeout(PING_TOTAL_TIMEOUT_SECONDS):
                    # Own both transports rather than closing LangChain's shared cached clients.
                    with DefaultHttpxClient(timeout=PING_PROVIDER_TIMEOUT_SECONDS) as http_client:
                        async with DefaultAsyncHttpxClient(
                            timeout=PING_PROVIDER_TIMEOUT_SECONDS
                        ) as http_async_client:
                            model = init_chat_model(
                                values.model_name,
                                model_provider="openai",
                                api_key=values.api_key.get_secret_value().strip(),
                                base_url=effective_base_url(values.base_url),
                                timeout=PING_PROVIDER_TIMEOUT_SECONDS,
                                max_retries=0,
                                max_tokens=PING_OUTPUT_TOKENS,
                                use_responses_api=False,
                                http_client=http_client,
                                http_async_client=http_async_client,
                                cache=False,
                                verbose=False,
                                callbacks=[],
                            )
                            # Discard the completion; no analysis graph, persistence or tracing.
                            with tracing_context(enabled=False):
                                await model.ainvoke("Reply only OK.", config={"callbacks": []})
            except APITimeoutError, TimeoutError:
                raise ModelSettingsError(
                    "model_ping_timeout", "模型连接检测超时，请稍后重试。", 504
                ) from None
            except APIConnectionError:
                raise ModelSettingsError(
                    "model_connection_failed", "无法连接模型服务，请检查 API 地址和网络。", 502
                ) from None
            except APIStatusError as exc:
                errors = {
                    401: ("model_authentication_failed", "API Key 无效或已失效，请更新后重试。"),
                    403: ("model_permission_denied", "当前 API Key 没有访问该模型的权限。"),
                    404: ("model_not_found", "未找到模型或接口路径，请检查模型名称和 API 地址。"),
                    429: ("model_rate_limited", "模型服务额度不足或请求过于频繁，请稍后重试。"),
                }
                code, message = errors.get(
                    exc.status_code,
                    ("model_service_failed", "模型服务未能完成检测，请检查配置或稍后重试。"),
                )
                raise ModelSettingsError(
                    code, message, exc.status_code if exc.status_code in errors else 502
                ) from None
            except Exception:
                raise ModelSettingsError(
                    "model_service_failed", "模型服务未能完成检测，请检查配置或稍后重试。", 502
                ) from None
            return ModelPingResponse(
                model_name=values.model_name,
                latency_ms=max(0, round((perf_counter() - started) * 1000)),
            )


def settings_http_error(exc: ModelSettingsError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message})


class ModelSettingsRoute(SafeRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await original(request)
            except ModelSettingsError as exc:
                raise settings_http_error(exc) from None

        return handler


router = APIRouter(prefix="/api/v1/settings", route_class=ModelSettingsRoute, tags=["settings"])
mutations = [Depends(require_local_mutation)]


@router.get("/ai", response_model=PublicModelSettings)
async def current_ai_settings(request: Request) -> PublicModelSettings:
    return request.app.state.model_settings.current()


@router.post("/ai", response_model=PublicModelSettings, dependencies=mutations)
async def save_ai_settings(body: ModelSettingsInput, request: Request) -> PublicModelSettings:
    return await request.app.state.model_settings.save(body)


@router.post("/ai/clear-key", response_model=PublicModelSettings, dependencies=mutations)
async def clear_ai_key(request: Request) -> PublicModelSettings:
    return await request.app.state.model_settings.clear_key()


@router.post("/ai/ping", response_model=ModelPingResponse, dependencies=mutations)
async def ping_ai_settings(request: Request) -> ModelPingResponse:
    if await request.body():
        raise ModelSettingsError(
            "model_ping_body_not_allowed", "连接检测只使用已保存配置，请勿提交请求参数。", 422
        )
    return await request.app.state.model_settings.ping()
