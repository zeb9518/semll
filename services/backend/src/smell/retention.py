"""Transactional history retention and persistent daily scheduling."""

import asyncio
import logging
import os
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool, model_validator
from redis.exceptions import RedisError
from sqlalchemy import delete, exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from smell.analysis.models import (
    AnalysisEvent,
    AnalysisMessageLink,
    AnalysisNotification,
    AnalysisUsageCall,
)
from smell.analysis.store import PREFERENCES_LOCK
from smell.db import AnalysisRecord, RawMessage, RetentionPreferences
from smell.message_settings import MessageSettingsRoute
from smell.repository import RepositoryUnavailable
from smell.telegram import require_local_mutation

logger = logging.getLogger(__name__)


class RetentionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retention_days: Literal[7, 15] = 15
    auto_cleanup: StrictBool = False


class CleanupFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def valid_range(self):
        if (self.start_date is None) != (self.end_date is None):
            raise ValueError("请同时选择开始和结束日期。")
        if self.start_date and (self.start_date > self.end_date or self.end_date == date.max):
            raise ValueError("日期范围无效。")
        return self

    def conditions(self, column):
        if self.start_date is None:
            return []
        timezone = ZoneInfo("Asia/Shanghai")
        return [
            column >= datetime.combine(self.start_date, time.min, timezone),
            column < datetime.combine(self.end_date + timedelta(days=1), time.min, timezone),
        ]


def cleanup_plan(cutoff, filters):
    """Shared selectors for preview and execution; keep protected rows in either path."""
    recent_link = exists(
        select(AnalysisMessageLink.raw_message_id)
        .join(RawMessage, RawMessage.id == AnalysisMessageLink.raw_message_id)
        .where(
            AnalysisMessageLink.event_id == AnalysisEvent.id,
            or_(RawMessage.published_at >= cutoff, RawMessage.received_at >= cutoff),
        )
    )
    events = select(AnalysisEvent.id).where(
        AnalysisEvent.created_at < cutoff,
        or_(AnalysisEvent.completed_at.is_(None), AnalysisEvent.completed_at < cutoff),
        AnalysisEvent.status != "processing",
        ~recent_link,
        *filters.conditions(AnalysisEvent.created_at),
    )
    legacy = select(AnalysisRecord.id).where(
        AnalysisRecord.created_at < cutoff, *filters.conditions(AnalysisRecord.created_at)
    )
    protected = or_(
        exists(
            select(AnalysisMessageLink.raw_message_id).where(
                AnalysisMessageLink.raw_message_id == RawMessage.id,
                AnalysisMessageLink.event_id.not_in(events),
            )
        ),
        exists(
            select(AnalysisEvent.id).where(
                AnalysisEvent.representative_raw_id == RawMessage.id,
                AnalysisEvent.id.not_in(events),
            )
        ),
        exists(
            select(AnalysisRecord.id).where(
                AnalysisRecord.raw_message_id == RawMessage.id, AnalysisRecord.id.not_in(legacy)
            )
        ),
    )
    messages = select(RawMessage.id).where(
        RawMessage.published_at < cutoff,
        RawMessage.received_at < cutoff,
        ~protected,
        *filters.conditions(RawMessage.published_at),
    )
    usage = select(AnalysisUsageCall.id).where(
        AnalysisUsageCall.created_at < cutoff,
        AnalysisUsageCall.status != "reserved",
        or_(AnalysisUsageCall.completed_at.is_(None), AnalysisUsageCall.completed_at < cutoff),
        *filters.conditions(AnalysisUsageCall.created_at),
    )
    notifications = select(AnalysisNotification.id).where(AnalysisNotification.event_id.in_(events))
    return {
        "messages": messages,
        "events": events,
        "legacy": legacy,
        "notifications": notifications,
        "usage_calls": usage,
    }


def process_memory_bytes():
    # Current resident memory of this API process, not host/container memory or a peak.
    try:
        return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except OSError, ValueError, IndexError:
        return None


class RetentionStore:
    def __init__(self, engine):
        self.sessions = async_sessionmaker(engine, expire_on_commit=False) if engine else None

    def _sessions(self):
        if self.sessions is None:
            raise RepositoryUnavailable("请先配置数据库并初始化数据表。")
        return self.sessions

    @staticmethod
    def serialize(row):
        return {
            "retention_days": row.retention_days if row else 15,
            "auto_cleanup": row.auto_cleanup if row else False,
            "last_cleanup_at": row.last_cleanup_at if row else None,
            "last_result": row.last_result if row else None,
        }

    async def preferences(self):
        async with self._sessions()() as session:
            return self.serialize(await session.get(RetentionPreferences, 1))

    async def locked(self, session):
        # Share the analysis scheduler lock, so selection and deletion cannot race.
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PREFERENCES_LOCK})
        await session.execute(insert(RetentionPreferences).values(id=1).on_conflict_do_nothing())
        return await session.get(RetentionPreferences, 1, with_for_update=True)

    async def save(self, body):
        async with self._sessions().begin() as session:
            row = await self.locked(session)
            row.retention_days = body.retention_days
            row.auto_cleanup = body.auto_cleanup
            return self.serialize(row)

    async def cleanup(self, *, scheduled=False, now=None, filters=None):
        now = now or datetime.now(UTC)
        async with self._sessions().begin() as session:
            row = await self.locked(session)
            if scheduled and (
                not row.auto_cleanup
                or (row.last_cleanup_at and now < row.last_cleanup_at + timedelta(days=1))
            ):
                return None
            cutoff = now - timedelta(days=row.retention_days)
            plan = cleanup_plan(cutoff, filters or CleanupFilter())
            # Delete messages first: selectors exclude references from retained analyses.
            # Only old raw rows are removed, so event eligibility remains unchanged.
            messages = await session.execute(
                delete(RawMessage).where(RawMessage.id.in_(plan["messages"]))
            )
            legacy = await session.execute(
                delete(AnalysisRecord).where(AnalysisRecord.id.in_(plan["legacy"]))
            )
            notifications = await session.execute(
                delete(AnalysisNotification).where(
                    AnalysisNotification.id.in_(plan["notifications"])
                )
            )
            await session.execute(
                delete(AnalysisMessageLink).where(AnalysisMessageLink.event_id.in_(plan["events"]))
            )
            events = await session.execute(
                delete(AnalysisEvent).where(AnalysisEvent.id.in_(plan["events"]))
            )
            usage = await session.execute(
                delete(AnalysisUsageCall).where(AnalysisUsageCall.id.in_(plan["usage_calls"]))
            )
            row.last_cleanup_at = now
            row.last_result = {
                "messages": messages.rowcount,
                "analyses": events.rowcount + legacy.rowcount,
                "usage_calls": usage.rowcount,
                "notifications": notifications.rowcount,
            }
            return self.serialize(row)

    async def preview(self, filters, *, now=None):
        now = now or datetime.now(UTC)
        async with self._sessions().begin() as session:
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            row = await session.get(RetentionPreferences, 1)
            days = row.retention_days if row else 15
            cutoff = now - timedelta(days=days)
            plan = cleanup_plan(cutoff, filters)
            counts = {
                name: await session.scalar(select(func.count()).select_from(query.subquery()))
                for name, query in plan.items()
            }
            counts["analyses"] = counts.pop("events") + counts.pop("legacy")
            return {
                "counts": counts,
                "cutoff": cutoff,
                "retention_days": days,
                "timezone": "Asia/Shanghai",
                "generated_at": now,
            }

    async def storage(self):
        tables = {
            "messages": ["raw_messages", "message_ad_classifications"],
            "analyses": [
                "analysis_records",
                "ai_analysis_events",
                "ai_analysis_message_links",
                "ai_analysis_notifications",
                "ai_analysis_usage_calls",
            ],
        }
        async with self._sessions()() as session:
            sizes = {}
            for category, names in tables.items():
                sizes[category] = sum(
                    [
                        await session.scalar(
                            text("SELECT pg_total_relation_size(to_regclass(:name))"),
                            {"name": name},
                        )
                        or 0
                        for name in names
                    ]
                )
            database = await session.scalar(text("SELECT pg_database_size(current_database())"))
            counts = {}
            for name, model in (
                ("messages", RawMessage),
                ("analyses", AnalysisEvent),
                ("legacy", AnalysisRecord),
            ):
                counts[name] = await session.scalar(select(func.count()).select_from(model))
            counts["analyses"] += counts.pop("legacy")
        return {
            "table_bytes": sizes,
            "history_bytes": sum(sizes.values()),
            "database_bytes": database,
            "api_memory_bytes": process_memory_bytes(),
            "counts": counts,
            "measured_at": datetime.now(UTC),
        }

    async def run(self):
        while True:
            try:
                await self.cleanup(scheduled=True)
            except Exception:
                logger.warning("History cleanup unavailable; will retry in one minute.")
            await asyncio.sleep(60)


class RetentionRoute(MessageSettingsRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            try:
                return await original(request)
            except RedisError:
                raise HTTPException(
                    503,
                    detail={
                        "code": "redis_unavailable",
                        "message": "Redis 暂不可用或不支持安全清理，请检查服务（需 Redis 8.2+）。"
                        "若清理中断，已完成的批次不会回滚，可刷新后重新预览。",
                    },
                ) from None

        return handler


router = APIRouter(prefix="/api/v1/settings/retention", route_class=RetentionRoute)


@router.get("")
async def preferences(request: Request):
    return await request.app.state.retention.preferences()


@router.post("", dependencies=[Depends(require_local_mutation)])
async def save(body: RetentionSettings, request: Request):
    return await request.app.state.retention.save(body)


@router.post("/cleanup", dependencies=[Depends(require_local_mutation)])
async def cleanup(request: Request, body: CleanupFilter | None = None):
    return await request.app.state.retention.cleanup(filters=body or CleanupFilter())


@router.post("/preview", dependencies=[Depends(require_local_mutation)])
async def preview(body: CleanupFilter, request: Request):
    return await request.app.state.retention.preview(body)


@router.get("/storage")
async def storage(request: Request):
    return await request.app.state.retention.storage()


@router.get("/queue/storage")
async def queue_storage(request: Request):
    return await request.app.state.queue_retention.storage()


@router.post("/queue/preview", dependencies=[Depends(require_local_mutation)])
async def queue_preview(body: CleanupFilter, request: Request):
    prefs = await request.app.state.retention.preferences()
    return await request.app.state.queue_retention.scan(body, prefs["retention_days"])


@router.post("/queue/cleanup", dependencies=[Depends(require_local_mutation)])
async def queue_cleanup(body: CleanupFilter, request: Request):
    prefs = await request.app.state.retention.preferences()
    return await request.app.state.queue_retention.scan(body, prefs["retention_days"], delete=True)
