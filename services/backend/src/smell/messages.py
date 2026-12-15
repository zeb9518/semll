"""Read-only, bounded queries for collected originals and actual analysis results."""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy.exc import SQLAlchemyError

from smell.repository import RepositoryUnavailable, SourceRepository

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["messages"])
PositiveID = Annotated[int | None, Query(gt=0, le=9_223_372_036_854_775_807)]
ChatID = Annotated[int | None, Query(ge=-9_223_372_036_854_775_808, le=9_223_372_036_854_775_807)]


@router.get("/messages")
async def messages(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before_id: PositiveID = None,
    chat_id: ChatID = None,
    ad_filter: Literal["exclude", "all", "only"] | None = None,
) -> dict:
    repository: SourceRepository = request.app.state.repository
    try:
        return await repository.messages(
            limit=limit, before_id=before_id, chat_id=chat_id, ad_filter=ad_filter
        )
    except (RepositoryUnavailable, SQLAlchemyError, OSError, TimeoutError) as exc:
        logger.warning("Message read failed (%s)", type(exc).__name__)
        raise HTTPException(
            503,
            detail={
                "code": "database_unavailable",
                "message": "暂时无法读取消息，请检查数据库服务后重试。",
            },
        ) from exc


@router.get("/events", tags=["events"])
async def events(request: Request) -> dict:
    repository: SourceRepository = request.app.state.repository
    if not repository.configured:
        return {"items": [], "total": 0, "mode": "scaffold"}
    try:
        return await repository.events()
    except (RepositoryUnavailable, SQLAlchemyError, OSError, TimeoutError) as exc:
        logger.warning("Event read failed (%s)", type(exc).__name__)
        raise HTTPException(
            503,
            detail={
                "code": "database_unavailable",
                "message": "暂时无法读取分析结果，请稍后重试。",
            },
        ) from exc
