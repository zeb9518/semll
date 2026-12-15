from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator
from sqlalchemy.exc import SQLAlchemyError

from smell.analysis.store import selected_profile_id
from smell.model_settings import ModelSettingsError
from smell.repository import RepositoryUnavailable
from smell.telegram import SafeRoute, require_local_mutation


class AnalysisSettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool
    daily_token_budget: StrictInt = Field(ge=1000, le=1_000_000)
    notifications_enabled: StrictBool
    screening_enabled: StrictBool = False
    screening_profile_id: str | None = Field(default=None, min_length=1, max_length=100)
    normal_profile_id: str | None = Field(default=None, min_length=1, max_length=100)
    urgent_profile_id: str | None = Field(default=None, min_length=1, max_length=100)


class BackfillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hours: Literal[24, 168, 720] | None = 168
    cursor: Annotated[StrictStr, Field(pattern=r"^[1-9][0-9]*$", max_length=19)] | None = None

    @field_validator("hours", mode="before")
    @classmethod
    def strict_hours(cls, value):
        if value is not None and type(value) is not int:
            raise ValueError("时间范围必须为整数或 null。")
        return value

    @field_validator("cursor")
    @classmethod
    def bounded_cursor(cls, value):
        if value is not None and int(value) > 9_223_372_036_854_775_807:
            raise ValueError("分页游标超出范围。")
        return value


class AnalysisRoute(SafeRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            try:
                return await original(request)
            except RepositoryUnavailable, SQLAlchemyError, OSError, TimeoutError:
                raise HTTPException(
                    503,
                    detail={
                        "code": "analysis_database_unavailable",
                        "message": "分析数据暂不可用，请检查数据库并完成初始化。",
                    },
                ) from None
            except ModelSettingsError:
                raise HTTPException(
                    503,
                    detail={
                        "code": "model_settings_unavailable",
                        "message": "无法读取已保存的 AI 配置。",
                    },
                ) from None

        return handler


router = APIRouter(prefix="/api/v1", route_class=AnalysisRoute, tags=["analysis"])
mutations = [Depends(require_local_mutation)]
PositiveID = Annotated[int, Query(gt=0, le=9_223_372_036_854_775_807)]
PathID = Annotated[int, Path(gt=0, le=9_223_372_036_854_775_807)]
EventStatus = Literal["pending", "processing", "completed", "failed", "budget_wait", "cancelled"]
Urgency = Literal["urgent", "normal", "low"]


@router.get("/settings/analysis")
async def preferences(request: Request):
    return await request.app.state.analysis.preferences()


@router.post("/settings/analysis", dependencies=mutations)
async def save_preferences(body: AnalysisSettingsInput, request: Request):
    for profile_id in {
        body.normal_profile_id,
        body.urgent_profile_id,
        body.screening_profile_id,
    } - {None}:
        try:
            request.app.state.model_profiles.resolve(profile_id)
        except ModelSettingsError:
            raise HTTPException(
                422,
                detail={
                    "code": "analysis_profile_not_found",
                    "message": "所选模型配置不存在，请重新选择。",
                },
            ) from None
    if body.enabled and body.screening_enabled:
        profile = request.app.state.model_profiles.resolve(
            body.screening_profile_id or body.normal_profile_id
        )
        if not profile.values.enabled or not profile.values.configured:
            raise HTTPException(
                409,
                detail={
                    "code": "model_not_enabled",
                    "message": "请先配置初筛模型并允许模型分析。",
                },
            )
    if body.enabled:
        for urgent in (False, True):
            try:
                profile = request.app.state.model_profiles.resolve(
                    selected_profile_id(body.normal_profile_id, body.urgent_profile_id, urgent)
                )
            except ModelSettingsError:
                raise HTTPException(
                    409,
                    detail={
                        "code": "model_not_enabled",
                        "message": "请先配置所选模型并允许模型分析。",
                    },
                ) from None
            if not profile.values.enabled or not profile.values.configured:
                raise HTTPException(
                    409,
                    detail={
                        "code": "model_not_enabled",
                        "message": "请先配置所选模型并允许模型分析。",
                    },
                )
    return await request.app.state.analysis.save_preferences(**body.model_dump())


@router.get("/analysis/events")
async def events(
    request: Request,
    cursor: PositiveID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    status: EventStatus | None = None,
    urgency: Urgency | None = None,
):
    return await request.app.state.analysis.events(cursor, limit, status, urgency)


@router.post("/analysis/backfill", dependencies=mutations)
async def backfill(body: BackfillInput, request: Request):
    preferences = await request.app.state.analysis.preferences()
    if not preferences["enabled"]:
        raise HTTPException(
            409,
            detail={
                "code": "analysis_not_enabled",
                "message": "请先开启自动分析，再手动分析已有消息。",
            },
        )
    try:
        selected = request.app.state.model_profiles.resolve(preferences.get("normal_profile_id"))
    except ModelSettingsError:
        raise HTTPException(
            409, detail={"code": "model_not_enabled", "message": "请先配置普通模型并允许模型分析。"}
        ) from None
    if not selected.values.enabled or not selected.values.configured:
        raise HTTPException(
            409, detail={"code": "model_not_enabled", "message": "请先配置普通模型并允许模型分析。"}
        )
    try:
        return await request.app.state.analysis.backfill(
            hours=body.hours, cursor=int(body.cursor) if body.cursor is not None else None
        )
    except ValueError:
        raise HTTPException(
            409,
            detail={
                "code": "analysis_not_enabled",
                "message": "请先开启自动分析，再手动分析已有消息。",
            },
        ) from None


@router.get("/analysis/events/{event_id}")
async def event(event_id: PathID, request: Request):
    result = await request.app.state.analysis.event(event_id)
    if result is None:
        raise HTTPException(404, detail={"code": "event_not_found", "message": "未找到分析事件。"})
    return result


@router.post("/analysis/events/{event_id}/retry", dependencies=mutations)
async def retry(event_id: PathID, request: Request):
    event = await request.app.state.analysis.event(event_id)
    if event is None:
        raise HTTPException(404, detail={"code": "event_not_found", "message": "未找到分析事件。"})
    preferences = await request.app.state.analysis.preferences()
    profile_id = selected_profile_id(
        preferences.get("normal_profile_id"),
        preferences.get("urgent_profile_id"),
        event["urgency"] == "urgent",
    )
    if preferences.get("screening_enabled") and event.get("screening") is None:
        profile_id = preferences.get("screening_profile_id") or preferences.get("normal_profile_id")
    values = request.app.state.model_profiles.resolve(profile_id).values
    if not values.enabled or not values.configured:
        raise HTTPException(
            409, detail={"code": "model_not_enabled", "message": "请先配置 AI 并允许模型分析。"}
        )
    try:
        result = await request.app.state.analysis.retry(event_id)
    except ValueError as exc:
        raise HTTPException(
            409, detail={"code": "event_retry_unavailable", "message": str(exc)}
        ) from None
    if result is None:
        raise HTTPException(404, detail={"code": "event_not_found", "message": "未找到分析事件。"})
    return result


@router.get("/analysis/usage")
async def usage(
    request: Request,
    profile_id: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    credential_version: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
):
    return await request.app.state.analysis.usage(profile_id, credential_version)


@router.get("/analysis/status")
async def status(request: Request):
    preferences = await request.app.state.analysis.preferences()
    readiness = {}
    for lane in ("normal", "urgent"):
        try:
            selected = request.app.state.model_profiles.resolve(
                selected_profile_id(
                    preferences.get("normal_profile_id"),
                    preferences.get("urgent_profile_id"),
                    lane == "urgent",
                )
            )
            readiness[f"{lane}_model_ready"] = (
                selected.values.enabled and selected.values.configured
            )
        except ModelSettingsError:
            readiness[f"{lane}_model_ready"] = False
    if preferences.get("screening_enabled"):
        try:
            selected = request.app.state.model_profiles.resolve(
                preferences.get("screening_profile_id") or preferences.get("normal_profile_id")
            )
            readiness["screening_model_ready"] = (
                selected.values.enabled and selected.values.configured
            )
        except ModelSettingsError:
            readiness["screening_model_ready"] = False
    result = await request.app.state.analysis.status(all(readiness.values()))
    return {**result, **readiness}


@router.get("/analysis/notifications")
async def notifications(
    request: Request,
    after_id: Annotated[int, Query(ge=0, le=9_223_372_036_854_775_807)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    unread_only: bool = False,
):
    return await request.app.state.analysis.notifications(after_id, limit, unread_only)


@router.post("/analysis/notifications/{notification_id}/read", dependencies=mutations)
async def read_notification(notification_id: PathID, request: Request):
    result = await request.app.state.analysis.read_notification(notification_id)
    if result is None:
        raise HTTPException(
            404, detail={"code": "notification_not_found", "message": "未找到通知。"}
        )
    return result


@router.post("/analysis/notifications/read-all", dependencies=mutations)
async def read_all_notifications(request: Request):
    return await request.app.state.analysis.read_all_notifications()
