"""Redis to PostgreSQL ingestion; acknowledge only after commit, never call a model."""

import asyncio
import json
import logging
import socket

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator
from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from smell.ad_filter import RULE_VERSION, classify_message
from smell.config import get_settings
from smell.db import MessageAdClassification, RawMessage, backfill_ad_classifications

logger = logging.getLogger(__name__)


class IncomingMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chat_id: int = Field(ge=-9_223_372_036_854_775_808, le=9_223_372_036_854_775_807)
    message_id: int = Field(gt=0, le=9_223_372_036_854_775_807)
    revision: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=20_000)
    source: str = Field(min_length=1, max_length=200)
    published_at: AwareDatetime

    @field_validator("text")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("empty message")
        return value


class InvalidMessage(ValueError):
    pass


async def process_message(fields: dict, sessions: async_sessionmaker) -> None:
    try:
        message = IncomingMessage.model_validate_json(fields["message"])
    except (KeyError, TypeError, ValidationError) as exc:
        raise InvalidMessage("invalid_message") from exc
    async with sessions.begin() as session:
        await session.execute(
            insert(RawMessage).values(**message.model_dump()).on_conflict_do_nothing()
        )
        stored = (
            await session.execute(
                select(RawMessage.id, RawMessage.text, MessageAdClassification.rule_version)
                .outerjoin(
                    MessageAdClassification, MessageAdClassification.raw_message_id == RawMessage.id
                )
                .where(
                    RawMessage.chat_id == message.chat_id,
                    RawMessage.message_id == message.message_id,
                    RawMessage.revision == message.revision,
                )
            )
        ).one()
        # Classify the durable original, not a conflicting redelivery's payload.
        if stored.rule_version != RULE_VERSION:
            result = classify_message(stored.text)
            statement = insert(MessageAdClassification).values(
                raw_message_id=stored.id,
                is_ad=result.is_ad,
                reasons=list(result.reasons),
                rule_version=result.rule_version,
            )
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
    # Exiting sessions.begin commits before the consumer acknowledges the entry.


async def consume_once(
    redis: Redis, sessions: async_sessionmaker, stream: str, group: str, consumer: str
) -> int:
    claimed = await redis.xautoclaim(stream, group, consumer, 60_000, "0-0", count=10)
    messages = claimed[1]
    if not messages:
        entries = await redis.xreadgroup(group, consumer, {stream: ">"}, count=10, block=5000)
        messages = entries[0][1] if entries else []
    for entry_id, fields in messages:
        try:
            await process_message(fields, sessions)
        except InvalidMessage:
            # A malformed entry cannot recover by retrying. Preserve it in a dead-letter stream.
            async with redis.pipeline(transaction=True) as pipeline:
                pipeline.xadd(
                    f"{stream}:dead",
                    {
                        "entry_id": entry_id,
                        "reason": "invalid_message",
                        "fields": json.dumps(fields, ensure_ascii=False),
                    },
                )
                pipeline.xack(stream, group, entry_id)
                await pipeline.execute()
            logger.warning("Invalid queue entry %s moved to dead letters", entry_id)
        except Exception as exc:
            logger.error("Entry %s failed (%s); left pending", entry_id, type(exc).__name__)
        else:
            await redis.xack(stream, group, entry_id)
    return len(messages)


async def run() -> None:
    settings = get_settings()
    if not settings.enable_worker:
        raise SystemExit("Worker disabled. Set ENABLE_WORKER=true to opt in.")
    if not settings.database_url or not settings.redis_url:
        raise SystemExit("Set DATABASE_URL and REDIS_URL before starting the worker.")
    redis = Redis.from_url(
        settings.redis_url.get_secret_value(),
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=10,
    )
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        connect_args={"timeout": 5, "command_timeout": 10},
    )
    sessions = async_sessionmaker(engine)
    consumer = socket.gethostname()
    try:
        # No schema changes here. Recover any raw rows written by an older worker
        # during an upgrade; idempotent batches run once before consuming new tasks.
        await backfill_ad_classifications(engine)
        while True:
            try:
                try:
                    await redis.xgroup_create(
                        settings.stream_name, settings.stream_group, id="0", mkstream=True
                    )
                except ResponseError as exc:
                    if "BUSYGROUP" not in str(exc):
                        raise
                await redis.set(f"{settings.stream_name}:worker", "running", ex=20)
                await consume_once(
                    redis, sessions, settings.stream_name, settings.stream_group, consumer
                )
            except RedisError as exc:
                logger.warning("Queue unavailable (%s); retrying", type(exc).__name__)
                await asyncio.sleep(3)
    finally:
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
