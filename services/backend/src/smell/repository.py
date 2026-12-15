"""Persistent sources and message reads. Tables are created by the explicit db command."""

from typing import Literal

from sqlalchemy import distinct, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from smell.config import Settings
from smell.db import (
    AnalysisRecord,
    MessageAdClassification,
    MessagePreferences,
    MessageSource,
    RawMessage,
)


class RepositoryUnavailable(RuntimeError):
    pass


class SourceRepository:
    def __init__(self, settings: Settings, engine: AsyncEngine | None = None):
        self.engine = engine
        if self.engine is None and settings.database_url:
            self.engine = create_async_engine(
                settings.database_url.get_secret_value(),
                pool_pre_ping=True,
                connect_args={"timeout": 5, "command_timeout": 10},
            )
        self.configured = self.engine is not None
        self.sessions = (
            async_sessionmaker(self.engine, expire_on_commit=False) if self.engine else None
        )

    def _sessions(self):
        if self.sessions is None:
            raise RepositoryUnavailable("数据库尚未配置，请先启动 PostgreSQL 服务。")
        return self.sessions

    @staticmethod
    def _source(row: MessageSource, count: int = 0, latest=None) -> dict:
        return {
            "chat_id": str(row.chat_id),
            "title": row.title,
            "username": row.username,
            "kind": row.kind,
            "enabled": row.enabled,
            "message_count": count,
            "latest_message_at": latest.isoformat() if latest else None,
        }

    async def list_sources(self) -> list[dict]:
        # Count logical messages, so edits do not inflate source message counts.
        statement = (
            select(
                MessageSource,
                func.count(distinct(RawMessage.message_id)),
                func.max(RawMessage.published_at),
            )
            .outerjoin(RawMessage, RawMessage.chat_id == MessageSource.chat_id)
            .group_by(MessageSource.chat_id)
            .order_by(MessageSource.created_at, MessageSource.chat_id)
        )
        async with self._sessions()() as session:
            rows = (await session.execute(statement)).all()
            return [self._source(source, count, latest) for source, count, latest in rows]

    async def upsert_source(
        self, chat_id: int, title: str, username: str | None, kind: str, enabled: bool
    ) -> dict:
        values = dict(
            chat_id=chat_id, title=title[:200], username=username, kind=kind, enabled=enabled
        )
        statement = insert(MessageSource).values(**values)
        statement = statement.on_conflict_do_update(
            index_elements=[MessageSource.chat_id],
            set_={key: value for key, value in values.items() if key != "chat_id"},
        ).returning(MessageSource)
        async with self._sessions().begin() as session:
            row = (await session.execute(statement)).scalar_one()
            return self._source(row)

    async def set_source_enabled(self, chat_id: int, enabled: bool) -> dict | None:
        async with self._sessions().begin() as session:
            row = await session.scalar(
                update(MessageSource)
                .where(MessageSource.chat_id == chat_id)
                .values(enabled=enabled)
                .returning(MessageSource)
            )
            return self._source(row) if row else None

    async def disable_all_sources(self) -> None:
        async with self._sessions().begin() as session:
            await session.execute(update(MessageSource).values(enabled=False))

    async def enabled_chat_ids(self) -> set[int]:
        async with self._sessions()() as session:
            return set(
                await session.scalars(
                    select(MessageSource.chat_id).where(MessageSource.enabled.is_(True))
                )
            )

    async def get_message_preferences(self) -> dict:
        async with self._sessions()() as session:
            row = await session.get(MessagePreferences, 1)
            return {
                "filter_ads": row.filter_ads if row else True,
                "refresh_interval_seconds": row.refresh_interval_seconds if row else 20,
            }

    async def save_message_preferences(
        self, filter_ads: bool, refresh_interval_seconds: int
    ) -> dict:
        values = {
            "filter_ads": filter_ads,
            "refresh_interval_seconds": refresh_interval_seconds,
        }
        statement = insert(MessagePreferences).values(id=1, **values)
        async with self._sessions().begin() as session:
            await session.execute(
                statement.on_conflict_do_update(index_elements=[MessagePreferences.id], set_=values)
            )
        return values

    async def messages(
        self,
        limit: int = 50,
        before_id: int | None = None,
        chat_id: int | None = None,
        ad_filter: Literal["exclude", "all", "only"] | None = None,
    ) -> dict:
        if ad_filter is None:
            preferences = await self.get_message_preferences()
            ad_filter = "exclude" if preferences["filter_ads"] else "all"
        condition = [RawMessage.chat_id == chat_id] if chat_id is not None else []
        suspected = func.coalesce(MessageAdClassification.is_ad, False)
        selected = [*condition]
        if ad_filter == "exclude":
            selected.append(suspected.is_(False))
        elif ad_filter == "only":
            selected.append(suspected.is_(True))
        statement = (
            select(RawMessage, suspected.label("is_ad"), MessageAdClassification.reasons)
            .outerjoin(
                MessageAdClassification, MessageAdClassification.raw_message_id == RawMessage.id
            )
            .where(*selected)
        )
        if before_id is not None:
            statement = statement.where(RawMessage.id < before_id)
        async with self._sessions()() as session:
            rows = (
                await session.execute(statement.order_by(RawMessage.id.desc()).limit(limit + 1))
            ).all()
            unfiltered_total, ad_total = (
                await session.execute(
                    select(
                        func.count(RawMessage.id),
                        func.count(RawMessage.id).filter(suspected.is_(True)),
                    )
                    .outerjoin(
                        MessageAdClassification,
                        MessageAdClassification.raw_message_id == RawMessage.id,
                    )
                    .where(*condition)
                )
            ).one()
            total = (
                unfiltered_total - ad_total
                if ad_filter == "exclude"
                else ad_total
                if ad_filter == "only"
                else unfiltered_total
            )
        has_more = len(rows) > limit
        rows = rows[:limit]
        return {
            "items": [
                {
                    "id": str(row.id),
                    "chat_id": str(row.chat_id),
                    "message_id": str(row.message_id),
                    "text": row.text,
                    "source": row.source,
                    "revision": row.revision,
                    "published_at": row.published_at.isoformat(),
                    "received_at": row.received_at.isoformat(),
                    "is_ad": is_ad,
                    "ad_reasons": reasons or [],
                }
                for row, is_ad, reasons in rows
            ],
            "next_cursor": str(rows[-1][0].id) if has_more else None,
            "total": total or 0,
            "ad_total": ad_total or 0,
            "unfiltered_total": unfiltered_total or 0,
            "ad_filter": ad_filter,
            "mode": "messages",
        }

    async def events(self, limit: int = 50) -> dict:
        # Offline graph diagnostics are never presented as financial intelligence.
        async with self._sessions()() as session:
            rows = list(
                await session.scalars(
                    select(AnalysisRecord)
                    .where(AnalysisRecord.mode == "live")
                    .order_by(AnalysisRecord.id.desc())
                    .limit(limit)
                )
            )
            total = await session.scalar(
                select(func.count())
                .select_from(AnalysisRecord)
                .where(AnalysisRecord.mode == "live")
            )
        return {
            "items": [
                {
                    "id": str(row.id),
                    "title": row.payload.get("content", {}).get("title", ""),
                    "summary": row.payload.get("content", {}).get("summary", ""),
                    "created_at": row.created_at.isoformat(),
                    "raw_message_id": str(row.raw_message_id),
                }
                for row in rows
            ],
            "total": total or 0,
            "mode": "live",
        }

    async def close(self) -> None:
        if self.engine:
            await self.engine.dispose()
