"""One locally owned Telegram session, with ephemeral browser login challenges.

Credentials and sessions stay on the server. This is a single-user local API;
it deliberately does not offer arbitrary username lookups or account management.
"""

import asyncio
import contextlib
import fcntl
import json
import math
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from redis.asyncio import Redis
from telethon import TelegramClient, errors, events

from smell.config import Settings


class TelegramFailure(Exception):
    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after
        super().__init__(message)


def session_base(path: str) -> Path:
    result = Path(path).expanduser().resolve()
    return result.with_suffix("") if result.suffix == ".session" else result


class SessionLock:
    """Shared by the API and legacy collector; never opens an occupied session."""

    def __init__(self, session_path: str):
        self.path = Path(str(session_base(session_path)) + ".lock")
        self.fd: int | None = None

    def acquire(self) -> None:
        if self.fd is not None:
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.parent.chmod(0o700)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise TelegramFailure(
                409,
                "session_in_use",
                "此 Telegram session 正被另一进程使用，请先停止旧采集器或其他 API 实例。",
            ) from None
        self.fd = fd

    def release(self) -> None:
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None


class TelegramManager:
    def __init__(self, settings: Settings, repository, client_factory=TelegramClient):
        self.settings = settings
        self.repository = repository
        self.client_factory = client_factory
        self.client = None
        self.redis = None
        self.base = session_base(settings.tg_session_path)
        self.credentials_path = Path(str(self.base) + ".credentials.json")
        self.session_lock = SessionLock(str(self.base))
        self.operation_lock = asyncio.Lock()
        self.api_id = settings.tg_api_id
        self.api_hash = settings.tg_api_hash.get_secret_value() if settings.tg_api_hash else None
        self.account_id: str | None = None
        self.state = "unconfigured"
        self.user = None
        self.error: str | None = None
        self.collector_error: str | None = None
        self.enabled_ids: set[int] = set()
        self.source_titles: dict[int, str] = {}
        self.sources_ready = False
        self.phone: str | None = None
        self.phone_code_hash: str | None = None
        self.challenge_deadline = 0.0
        self.code_cooldown_until = 0.0
        self.flood_until = 0.0
        self.dialog_snapshot: list[dict] = []
        self.dialog_generation = ""
        self.dialog_deadline = 0.0
        self._load_credentials()

    def _load_credentials(self) -> None:
        if self.credentials_path.exists():
            try:
                data = json.loads(self.credentials_path.read_text())
                # Browser edits survive restart; environment variables are bootstrap defaults.
                self.api_id = int(data["api_id"])
                self.api_hash = str(data["api_hash"])
                self.account_id = data.get("account_id")
                self.credentials_path.chmod(0o600)
            except OSError, ValueError, KeyError, TypeError:
                self.error = "本地 Telegram 凭据文件无法读取，请重新配置。"
        self.state = "disconnected" if self.configured else "unconfigured"

    @property
    def configured(self) -> bool:
        return bool(self.api_id and self.api_hash)

    def _persist_credentials(self) -> None:
        self.credentials_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.credentials_path.parent.chmod(0o700)
        temporary = self.credentials_path.with_name(self.credentials_path.name + ".tmp")
        fd = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as file:
                json.dump(
                    {
                        "api_id": self.api_id,
                        "api_hash": self.api_hash,
                        "account_id": self.account_id,
                    },
                    file,
                )
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.credentials_path)
        finally:
            temporary.unlink(missing_ok=True)

    def _clear_challenge(self) -> None:
        self.phone = None
        self.phone_code_hash = None
        self.challenge_deadline = 0

    def status(self) -> dict:
        if (
            self.state in {"code_required", "password_required"}
            and self.challenge_deadline <= time.monotonic()
        ):
            self._clear_challenge()
            self.state = "disconnected"
            self.error = "登录验证已过期，请重新获取验证码。"
        # A temporary transport drop must not erase authenticated state: Telethon
        # reconnects in the background and message delivery should then resume.
        effective_state = self.state
        if self.state == "connected" and (not self.client or not self.client.is_connected()):
            effective_state = "disconnected"
        listening = effective_state == "connected" and bool(self.enabled_ids) and self.sources_ready
        if self.collector_error:
            collector = {"state": "error", "message": self.collector_error}
        elif listening:
            collector = {
                "state": "listening",
                "message": f"正在监听 {len(self.enabled_ids)} 个已选消息源。",
            }
        else:
            collector = {"state": "stopped", "message": "尚未连接或未启用消息源。"}
        return {
            "state": effective_state,
            "configured": self.configured,
            "user": self.user,
            "error": self.error,
            "collector": collector,
        }

    async def report_status(self) -> dict:
        current = self.status()
        if (
            current["state"] == "connected"
            and self.enabled_ids
            and self.sources_ready
            and self.redis
        ):
            try:
                running = await asyncio.wait_for(
                    self.redis.get(f"{self.settings.stream_name}:worker"), timeout=2
                )
                self.collector_error = (
                    None if running else "入库 Worker 未运行，消息会暂存在队列中；请启动 Worker。"
                )
            except Exception:
                self.collector_error = "Redis 不可用，消息监听暂时无法入队。"
        return self.status()

    @asynccontextmanager
    async def operation(self, *, check_cooldown=True):
        try:
            await asyncio.wait_for(self.operation_lock.acquire(), timeout=2)
        except TimeoutError:
            raise TelegramFailure(
                409, "operation_in_progress", "另一个 Telegram 操作正在进行，请稍后重试。"
            ) from None
        try:
            if check_cooldown and self.flood_until > time.monotonic():
                remaining = math.ceil(self.flood_until - time.monotonic())
                raise TelegramFailure(
                    429, "flood_wait", f"Telegram 限流，请 {remaining} 秒后重试。", remaining
                )
            try:
                async with asyncio.timeout(self.settings.telegram_request_timeout_seconds):
                    yield
                self.error = None
            except TelegramFailure as exc:
                self.error = exc.message
                raise
            except errors.FloodWaitError as exc:
                seconds = max(1, int(exc.seconds))
                self.flood_until = time.monotonic() + seconds
                self.error = f"Telegram 限流，请 {seconds} 秒后重试。"
                raise TelegramFailure(429, "flood_wait", self.error, seconds) from None
            except errors.PhoneCodeExpiredError:
                self._clear_challenge()
                self.state = "disconnected"
                self.error = "验证码已过期，请重新获取。"
                raise TelegramFailure(400, "code_expired", self.error) from None
            except errors.PhoneCodeInvalidError:
                self.error = "验证码不正确，请检查后重试。"
                raise TelegramFailure(400, "code_invalid", self.error) from None
            except errors.PasswordHashInvalidError:
                self.error = "两步验证密码不正确，请重试。"
                raise TelegramFailure(400, "password_invalid", self.error) from None
            except errors.PhoneNumberInvalidError:
                self.error = "手机号格式无效，请包含国家区号。"
                raise TelegramFailure(400, "phone_invalid", self.error) from None
            except errors.ApiIdInvalidError:
                self.error = "Telegram API ID 或 API Hash 无效，请检查应用凭据。"
                raise TelegramFailure(400, "api_credentials_invalid", self.error) from None
            except errors.UnauthorizedError:
                self.state = "disconnected"
                self.user = None
                self.enabled_ids.clear()
                self._clear_challenge()
                self.error = "Telegram 登录已失效，请重新登录。"
                raise TelegramFailure(401, "session_expired", self.error) from None
            except TimeoutError, ConnectionError, OSError:
                self.error = "连接 Telegram 超时或网络不可用，请检查网络后重试。"
                raise TelegramFailure(504, "telegram_unreachable", self.error) from None
            except errors.RPCError:
                self.error = "Telegram 暂时无法完成此操作，请稍后重试。"
                raise TelegramFailure(502, "telegram_error", self.error) from None
            except Exception:
                self.error = "操作未完成，请检查数据库、Redis 与本地配置后重试。"
                raise TelegramFailure(503, "service_unavailable", self.error) from None
        finally:
            self.operation_lock.release()

    async def _ensure_client(self) -> None:
        if not self.configured:
            raise TelegramFailure(409, "not_configured", "请先配置 Telegram API ID 和 API Hash。")
        if self.client is None:
            self.session_lock.acquire()
            session_file = Path(str(self.base) + ".session")
            fd = os.open(session_file, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            os.fchmod(fd, 0o600)
            os.close(fd)
            try:
                self.client = self.client_factory(
                    str(self.base),
                    self.api_id,
                    self.api_hash,
                    timeout=10,
                    request_retries=1,
                    connection_retries=1,
                    flood_sleep_threshold=0,
                    auto_reconnect=True,
                )
                self.client.add_event_handler(self._publish, events.NewMessage())
                self.client.add_event_handler(self._publish, events.MessageEdited())
            except Exception:
                self.session_lock.release()
                raise
        if not self.client.is_connected():
            await self.client.connect()

    async def _activate(self) -> None:
        me = await self.client.get_me()
        if me is None:
            self.state = "disconnected"
            return
        account_id = str(me.id)
        self.state = "connected"
        self.user = {
            "id": account_id,
            "display_name": " ".join(
                filter(None, [getattr(me, "first_name", None), getattr(me, "last_name", None)])
            )
            or "Telegram 用户",
            "username": getattr(me, "username", None),
        }
        self._clear_challenge()
        self.dialog_snapshot = []
        self.dialog_generation = ""
        self.sources_ready = False
        try:
            await self._refresh_sources()
        except Exception:
            self.enabled_ids.clear()
            self.collector_error = "Telegram 已连接，但消息源数据库不可用，监听尚未启动。"

    async def _refresh_sources(self) -> None:
        if self.user and self.account_id != self.user["id"]:
            # Also runs when a failed account-switch database reset is retried later.
            self.sources_ready = False
            self.enabled_ids.clear()
            await self.repository.disable_all_sources()
            self.account_id = self.user["id"]
            self._persist_credentials()
        self.enabled_ids = set(await self.repository.enabled_chat_ids())
        self.source_titles = {
            int(row["chat_id"]): row["title"] for row in await self.repository.list_sources()
        }
        self.sources_ready = True
        self.collector_error = None
        if self.enabled_ids:
            if not self.settings.redis_url:
                self.collector_error = "未配置 Redis，消息监听无法入队。"
                return
            if self.redis is None:
                self.redis = Redis.from_url(
                    self.settings.redis_url.get_secret_value(), decode_responses=True
                )
            try:
                await asyncio.wait_for(self.redis.ping(), timeout=3)
                await self.report_status()
            except Exception:
                self.collector_error = "Redis 不可用，消息监听暂时无法入队。"

    async def start(self) -> None:
        if not self.configured:
            return
        try:
            await self.reconnect()
        except TelegramFailure:
            pass  # status exposes a safe error; API remains usable for repair.

    async def close(self) -> None:
        self._clear_challenge()
        if self.client:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.client.disconnect(), timeout=5)
            self.client = None
        if self.redis:
            with contextlib.suppress(Exception):
                await self.redis.aclose()
            self.redis = None
        self.session_lock.release()

    async def configure(self, api_id: int, api_hash: str) -> dict:
        async with self.operation(check_cooldown=False):
            if self.user is not None:
                raise TelegramFailure(
                    409, "logout_required", "请先退出 Telegram 登录，再修改应用凭据。"
                )
            if self.client:
                await self.client.disconnect()
                self.client = None
            self.session_lock.acquire()
            self.api_id, self.api_hash = api_id, api_hash
            self._persist_credentials()
            self._clear_challenge()
            self.state = "disconnected"
        return self.status()

    async def reconnect(self) -> dict:
        async with self.operation():
            await self._ensure_client()
            if await self.client.is_user_authorized():
                await self._activate()
            else:
                self.state = "disconnected"
                self.user = None
                self.enabled_ids.clear()
        return self.status()

    async def send_code(self, phone: str) -> dict:
        async with self.operation():
            if self.state == "connected":
                raise TelegramFailure(
                    409, "already_connected", "请先退出当前账号，再登录其他账号。"
                )
            remaining = math.ceil(self.code_cooldown_until - time.monotonic())
            if remaining > 0:
                raise TelegramFailure(
                    429, "code_cooldown", f"请 {remaining} 秒后再发送验证码。", remaining
                )
            await self._ensure_client()
            self._clear_challenge()
            sent = await self.client.send_code_request(phone)
            self.phone = phone
            self.phone_code_hash = sent.phone_code_hash
            self.challenge_deadline = (
                time.monotonic() + self.settings.telegram_login_code_ttl_seconds
            )
            self.code_cooldown_until = time.monotonic() + 60
            self.state = "code_required"
        return self.status()

    def _require_challenge(self, state: str) -> None:
        if self.state != state or not self.phone or not self.phone_code_hash:
            raise TelegramFailure(409, "login_step_required", "登录步骤已失效，请重新获取验证码。")
        if self.challenge_deadline <= time.monotonic():
            self._clear_challenge()
            self.state = "disconnected"
            raise TelegramFailure(400, "code_expired", "登录验证已过期，请重新获取验证码。")

    async def verify_code(self, code: str) -> dict:
        async with self.operation():
            self._require_challenge("code_required")
            await self._ensure_client()
            try:
                await self.client.sign_in(
                    phone=self.phone, code=code, phone_code_hash=self.phone_code_hash
                )
            except errors.SessionPasswordNeededError:
                self.state = "password_required"
            else:
                await self._activate()
        return self.status()

    async def verify_password(self, password: str) -> dict:
        async with self.operation():
            self._require_challenge("password_required")
            await self._ensure_client()
            await self.client.sign_in(password=password)
            await self._activate()
        return self.status()

    async def logout(self) -> dict:
        async with self.operation(check_cooldown=False):
            # Stop local ingestion immediately, even if a remote logout later fails.
            self.enabled_ids.clear()
            self.sources_ready = False
            self._clear_challenge()
            if self.client:
                if self.user is not None:
                    # A failed remote revocation is an error, never reported as logged out.
                    await self._ensure_client()
                    logged_out = await self.client.log_out()
                    if logged_out is False:
                        raise TelegramFailure(
                            502, "logout_failed", "Telegram 未确认退出，请重新连接后重试。"
                        )
                await self.client.disconnect()
                self.client = None
            self.user = None
            self.state = "disconnected" if self.configured else "unconfigured"
            self.collector_error = None
            self.account_id = None
            if self.configured:
                self._persist_credentials()
            try:
                await asyncio.wait_for(self.repository.disable_all_sources(), timeout=3)
            except Exception:
                self.collector_error = "已退出；消息源数据库暂不可用，下次登录会先停用旧消息源。"
            self.dialog_snapshot = []
            self.dialog_generation = ""
            self.session_lock.release()
        return self.status()

    def _require_connected(self) -> None:
        if self.status()["state"] != "connected":
            raise TelegramFailure(401, "telegram_not_connected", "请先登录 Telegram。")

    async def _fetch_dialogs(self) -> list[dict]:
        result = []
        for dialog in await self.client.get_dialogs(limit=None):
            if not (dialog.is_group or dialog.is_channel):
                continue
            result.append(
                {
                    "chat_id": str(dialog.id),
                    "title": dialog.name,
                    "username": getattr(dialog.entity, "username", None),
                    "kind": "group" if dialog.is_group else "channel",
                    "enabled": dialog.id in self.enabled_ids,
                }
            )
        return result

    async def dialogs(self, cursor: str | None) -> dict:
        async with self.operation():
            self._require_connected()
            start = 0
            if cursor:
                try:
                    generation, offset = cursor.split(":", 1)
                    start = int(offset)
                    assert generation == self.dialog_generation
                    assert 0 <= start < len(self.dialog_snapshot)
                    assert self.dialog_deadline > time.monotonic()
                except ValueError, AssertionError:
                    raise TelegramFailure(
                        409, "cursor_expired", "群组列表已更新，请重新刷新。"
                    ) from None
            else:
                self.dialog_snapshot = await self._fetch_dialogs()
                self.dialog_generation = uuid.uuid4().hex
                self.dialog_deadline = time.monotonic() + 300
            items = [
                {**item, "enabled": int(item["chat_id"]) in self.enabled_ids}
                for item in self.dialog_snapshot[start : start + 100]
            ]
            next_offset = start + 100
            next_cursor = (
                f"{self.dialog_generation}:{next_offset}"
                if next_offset < len(self.dialog_snapshot)
                else None
            )
        return {"items": items, "next_cursor": next_cursor}

    async def save_source(self, chat_id: int, enabled: bool, *, patch: bool = False) -> dict:
        async with self.operation():
            if patch and not enabled:
                result = await self.repository.set_source_enabled(chat_id, False)
                if result is None:
                    raise TelegramFailure(404, "source_not_found", "消息源不存在。")
                self.enabled_ids.discard(chat_id)
                return result
            self._require_connected()
            if not self.sources_ready:
                await self._refresh_sources()
            # Validate current membership via dialogs, not a public username/entity lookup.
            available = await self._fetch_dialogs()
            selected = next((item for item in available if int(item["chat_id"]) == chat_id), None)
            if selected is None:
                raise TelegramFailure(
                    403, "source_unavailable", "该群组或频道不在当前账号可访问的会话中。"
                )
            if patch:
                result = await self.repository.set_source_enabled(chat_id, enabled)
                if result is None:
                    raise TelegramFailure(
                        404, "source_not_found", "消息源不存在，请先从群组列表添加。"
                    )
            else:
                result = await self.repository.upsert_source(
                    chat_id=chat_id,
                    title=selected["title"],
                    username=selected["username"],
                    kind=selected["kind"],
                    enabled=enabled,
                )
            await self._refresh_sources()
        return result

    async def _publish(self, event) -> None:
        if (
            not self.sources_ready
            or self.state != "connected"
            or event.chat_id not in self.enabled_ids
        ):
            return
        if not event.raw_text:
            return
        if not self.settings.redis_url:
            self.collector_error = "未配置 Redis，消息无法入队。"
            return
        if self.redis is None:
            self.redis = Redis.from_url(
                self.settings.redis_url.get_secret_value(), decode_responses=True
            )
        message = {
            "chat_id": event.chat_id,
            "message_id": event.id,
            "revision": event.message.edit_date.isoformat()
            if event.message.edit_date
            else "original",
            "text": event.raw_text,
            "source": self.source_titles.get(event.chat_id, str(event.chat_id)),
            "published_at": event.date.isoformat(),
        }
        try:
            await asyncio.wait_for(
                self.redis.xadd(
                    self.settings.stream_name, {"message": json.dumps(message, ensure_ascii=False)}
                ),
                timeout=5,
            )
            self.collector_error = None
        except Exception:
            self.collector_error = "消息入队失败，请检查 Redis。断线期间的缺失消息需要后续补采。"


class SafeRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await original(request)
            except RequestValidationError as exc:
                # FastAPI's default 422 includes raw input; login values must never echo.
                safe = [
                    {"loc": error["loc"], "type": error["type"], "msg": "字段格式不正确"}
                    for error in exc.errors()
                ]
                raise HTTPException(
                    422, detail={"code": "validation_error", "errors": safe}
                ) from None
            except TelegramFailure as exc:
                headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
                raise HTTPException(
                    exc.status,
                    detail={
                        "code": exc.code,
                        "message": exc.message,
                        "retry_after": exc.retry_after,
                    },
                    headers=headers,
                ) from None

        return handler


async def require_local_mutation(request: Request) -> None:
    if request.headers.get("x-smell-request") != "1":
        raise HTTPException(
            403, detail={"code": "request_header_required", "message": "请求缺少本地操作标识。"}
        )
    origin = request.headers.get("origin")
    if origin:
        if origin not in request.app.state.telegram.settings.cors_origins:
            raise HTTPException(
                403, detail={"code": "origin_forbidden", "message": "不允许此来源执行操作。"}
            )
    elif not request.client or request.client.host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(
            403, detail={"code": "local_request_required", "message": "此接口仅接受本地请求。"}
        )


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CredentialsInput(InputModel):
    api_id: int = Field(gt=0, le=2_147_483_647)
    api_hash: SecretStr = Field(min_length=32, max_length=32)


class PhoneInput(InputModel):
    phone: str = Field(pattern=r"^\+[1-9]\d{5,14}$", max_length=16)


class CodeInput(InputModel):
    code: SecretStr = Field(min_length=3, max_length=12)


class PasswordInput(InputModel):
    password: SecretStr = Field(min_length=1, max_length=256)


class SourceInput(InputModel):
    chat_id: str = Field(pattern=r"^-?\d{1,20}$")
    enabled: bool


class SourcePatch(InputModel):
    enabled: bool


router = APIRouter(prefix="/api/v1", route_class=SafeRoute, tags=["telegram"])
mutations = [Depends(require_local_mutation)]


@router.get("/telegram/status")
async def telegram_status(request: Request):
    return await request.app.state.telegram.report_status()


@router.post("/telegram/config", dependencies=mutations)
async def configure(body: CredentialsInput, request: Request):
    return await request.app.state.telegram.configure(body.api_id, body.api_hash.get_secret_value())


@router.post("/telegram/login/code", dependencies=mutations)
async def send_code(body: PhoneInput, request: Request):
    return await request.app.state.telegram.send_code(body.phone)


@router.post("/telegram/login/verify", dependencies=mutations)
async def verify_code(body: CodeInput, request: Request):
    return await request.app.state.telegram.verify_code(body.code.get_secret_value())


@router.post("/telegram/login/password", dependencies=mutations)
async def verify_password(body: PasswordInput, request: Request):
    return await request.app.state.telegram.verify_password(body.password.get_secret_value())


@router.post("/telegram/logout", dependencies=mutations)
async def logout(request: Request):
    return await request.app.state.telegram.logout()


@router.post("/telegram/reconnect", dependencies=mutations)
async def reconnect(request: Request):
    return await request.app.state.telegram.reconnect()


@router.get("/telegram/dialogs")
async def dialogs(request: Request, cursor: str | None = Query(default=None, max_length=100)):
    return await request.app.state.telegram.dialogs(cursor)


@router.get("/sources")
async def sources(request: Request):
    manager = request.app.state.telegram
    async with manager.operation(check_cooldown=False):
        return {"items": await manager.repository.list_sources()}


@router.post("/sources", dependencies=mutations)
async def add_source(body: SourceInput, request: Request):
    return await request.app.state.telegram.save_source(int(body.chat_id), body.enabled)


@router.patch("/sources/{chat_id}", dependencies=mutations)
async def change_source(chat_id: int, body: SourcePatch, request: Request):
    return await request.app.state.telegram.save_source(chat_id, body.enabled, patch=True)
