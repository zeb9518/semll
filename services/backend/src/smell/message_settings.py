"""Local display preferences; saving never changes or deletes collected messages."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator
from sqlalchemy.exc import SQLAlchemyError

from smell.repository import RepositoryUnavailable
from smell.telegram import SafeRoute, require_local_mutation


class MessageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filter_ads: StrictBool
    refresh_interval_seconds: StrictInt = Field(ge=0, le=3600)

    @field_validator("refresh_interval_seconds")
    @classmethod
    def valid_interval(cls, value: int) -> int:
        if 0 < value < 5:
            raise ValueError("刷新间隔必须为 0（手动刷新）或 5 至 3600 秒。")
        return value


class MessageSettingsRoute(SafeRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await original(request)
            except RepositoryUnavailable, SQLAlchemyError, OSError, TimeoutError:
                raise HTTPException(
                    503,
                    detail={
                        "code": "database_unavailable",
                        "message": "暂时无法读取或保存消息设置，"
                        "请检查 PostgreSQL 服务并完成数据库初始化。",
                    },
                ) from None

        return handler


router = APIRouter(prefix="/api/v1/settings", route_class=MessageSettingsRoute, tags=["settings"])


@router.get("/messages", response_model=MessageSettings)
async def current_message_settings(request: Request) -> dict:
    return await request.app.state.repository.get_message_preferences()


@router.post(
    "/messages", response_model=MessageSettings, dependencies=[Depends(require_local_mutation)]
)
async def save_message_settings(body: MessageSettings, request: Request) -> dict:
    return await request.app.state.repository.save_message_preferences(**body.model_dump())
