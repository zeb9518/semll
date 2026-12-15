"""Development schema. Run `python -m smell.db` explicitly to create missing tables.

Existing tables and data are preserved; column changes require future versioned
migrations. API startup never creates or changes database tables.
"""

import asyncio
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from smell.ad_filter import RULE_VERSION, classify_message
from smell.analysis.models import AnalysisBase
from smell.config import get_settings


class Base(DeclarativeBase):
    pass


class MessageSource(Base):
    __tablename__ = "message_sources"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    username: Mapped[str | None] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RawMessage(Base):
    __tablename__ = "raw_messages"
    __table_args__ = (UniqueConstraint("chat_id", "message_id", "revision"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int] = mapped_column(BigInteger)
    revision: Mapped[str] = mapped_column(String(80), default="original")
    text: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(200))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class AnalysisRecord(Base):
    __tablename__ = "analysis_records"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # The demo worker uses one result per raw message. Future event aggregation
    # will have its own event ID/version and a message-to-event association table.
    raw_message_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    mode: Mapped[str] = mapped_column(String(20))
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MessageAdClassification(Base):
    __tablename__ = "message_ad_classifications"

    raw_message_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("raw_messages.id", ondelete="CASCADE"), primary_key=True
    )
    is_ad: Mapped[bool] = mapped_column(Boolean, index=True)
    reasons: Mapped[list[str]] = mapped_column(JSONB)
    rule_version: Mapped[str] = mapped_column(String(80))
    classified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MessagePreferences(Base):
    __tablename__ = "message_preferences"
    __table_args__ = (
        CheckConstraint("id = 1", name="message_preferences_singleton"),
        CheckConstraint(
            "refresh_interval_seconds = 0 OR refresh_interval_seconds BETWEEN 5 AND 3600",
            name="message_preferences_refresh_bounds",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    filter_ads: Mapped[bool] = mapped_column(Boolean, default=True)
    refresh_interval_seconds: Mapped[int] = mapped_column(Integer, default=20)


class RetentionPreferences(Base):
    __tablename__ = "retention_preferences"
    __table_args__ = (
        CheckConstraint("id = 1"),
        CheckConstraint("retention_days IN (7, 15)"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    retention_days: Mapped[int] = mapped_column(Integer, default=15)
    auto_cleanup: Mapped[bool] = mapped_column(Boolean, default=False)
    last_cleanup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_result: Mapped[dict | None] = mapped_column(JSONB)


async def backfill_ad_classifications(engine: AsyncEngine, batch_size: int = 500) -> int:
    """Classify missing/outdated derived rows in bounded, restartable transactions.

    Raw text and source rows are never updated. A second run with the same rules
    makes no changes. No message content is logged or sent outside the process.
    """
    if not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be between 1 and 1000")
    sessions = async_sessionmaker(engine)
    after_id = 0
    count = 0
    while True:
        async with sessions.begin() as session:
            rows = (
                await session.execute(
                    select(RawMessage.id, RawMessage.text)
                    .outerjoin(
                        MessageAdClassification,
                        MessageAdClassification.raw_message_id == RawMessage.id,
                    )
                    .where(
                        RawMessage.id > after_id,
                        or_(
                            MessageAdClassification.raw_message_id.is_(None),
                            MessageAdClassification.rule_version != RULE_VERSION,
                        ),
                    )
                    .order_by(RawMessage.id)
                    .limit(batch_size)
                )
            ).all()
            if not rows:
                return count
            values = []
            for row in rows:
                result = classify_message(row.text)
                values.append(
                    {
                        "raw_message_id": row.id,
                        "is_ad": result.is_ad,
                        "reasons": list(result.reasons),
                        "rule_version": result.rule_version,
                    }
                )
            statement = insert(MessageAdClassification).values(values)
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[MessageAdClassification.raw_message_id],
                    set_={
                        "is_ad": statement.excluded.is_ad,
                        "reasons": statement.excluded.reasons,
                        "rule_version": statement.excluded.rule_version,
                        "classified_at": func.now(),
                    },
                    where=MessageAdClassification.rule_version != RULE_VERSION,
                )
            )
        after_id = rows[-1].id
        count += len(rows)


async def initialize_schema() -> None:
    settings = get_settings()
    if not settings.database_url:
        raise SystemExit("Set DATABASE_URL before initializing the development schema.")
    engine = create_async_engine(settings.database_url.get_secret_value())
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.run_sync(AnalysisBase.metadata.create_all)
            # Additive, idempotent migration for existing installations; never run on API startup.
            for statement in (
                "ALTER TABLE ai_analysis_preferences "
                "ADD COLUMN IF NOT EXISTS screening_enabled BOOLEAN NOT NULL DEFAULT false",
                "ALTER TABLE ai_analysis_preferences "
                "ADD COLUMN IF NOT EXISTS screening_profile_id VARCHAR(100)",
                "ALTER TABLE ai_analysis_events ADD COLUMN IF NOT EXISTS screening JSONB",
                "ALTER TABLE ai_analysis_usage_calls "
                "ADD COLUMN IF NOT EXISTS stage VARCHAR(20) NOT NULL DEFAULT 'analysis'",
            ):
                await connection.execute(text(statement))
        classified = await backfill_ad_classifications(engine)
        print(
            f"Schema ready; classified {classified} existing message revisions with {RULE_VERSION}."
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(initialize_schema())
