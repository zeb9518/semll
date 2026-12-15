"""Opt-in integration checks with isolated PostgreSQL schemas and Redis streams.

Run from the repository root with SMELL_RUN_INTEGRATION=1 and DATABASE_URL /
REDIS_URL set: node scripts/backend.mjs run pytest tests/test_ingestion.py -q
No Telegram connection, model call, public tables or existing streams are used.
"""

import json
import os
from dataclasses import dataclass
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import event, func, insert, select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session

from smell.ad_filter import RULE_VERSION, classify_message
from smell.config import Settings
from smell.db import (
    AnalysisRecord,
    Base,
    MessageAdClassification,
    MessagePreferences,
    RawMessage,
    backfill_ad_classifications,
)
from smell.repository import SourceRepository
from smell.worker import IncomingMessage, consume_once, process_message

pytestmark = pytest.mark.skipif(
    os.environ.get("SMELL_RUN_INTEGRATION") != "1",
    reason="Set SMELL_RUN_INTEGRATION=1 to explicitly allow isolated database/queue tests.",
)


@dataclass
class IngestionResources:
    engine: AsyncEngine
    sessions: async_sessionmaker
    repository: SourceRepository
    redis: Redis
    stream: str
    group: str


@pytest_asyncio.fixture
async def ingestion():
    database_url = os.environ.get("DATABASE_URL")
    redis_url = os.environ.get("REDIS_URL")
    if not database_url or not redis_url:
        pytest.fail("Integration tests require DATABASE_URL and REDIS_URL in the environment.")

    test_id = uuid4().hex
    schema = f"smell_test_{test_id}"
    stream = f"smell:test:{test_id}"
    group = f"test:{test_id}"
    admin = create_async_engine(database_url, connect_args={"timeout": 5, "command_timeout": 10})
    engine = create_async_engine(
        database_url,
        connect_args={
            "timeout": 5,
            "command_timeout": 10,
            "server_settings": {"search_path": schema},
        },
    )
    redis = Redis.from_url(
        redis_url, decode_responses=True, socket_connect_timeout=5, socket_timeout=10
    )
    schema_created = False
    queue_created = False
    try:
        # The identifier is generated above from a UUID, never from external input.
        async with admin.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        schema_created = True
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await redis.xgroup_create(stream, group, id="0", mkstream=True)
        queue_created = True
        yield IngestionResources(
            engine=engine,
            sessions=async_sessionmaker(engine),
            repository=SourceRepository(Settings(_env_file=None), engine=engine),
            redis=redis,
            stream=stream,
            group=group,
        )
    finally:
        try:
            if queue_created:
                # Delete only this fixture's randomly named queue and dead-letter queue.
                await redis.delete(stream, f"{stream}:dead")
        finally:
            await redis.aclose()
            await engine.dispose()
            try:
                if schema_created:
                    async with admin.begin() as connection:
                        await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            finally:
                await admin.dispose()


def incoming(
    message_id: int = 1,
    chat_id: int = -1001234567890,
    revision: str = "original",
    message_text: str = "原文：示例消息",
) -> dict[str, str]:
    return {
        "message": json.dumps(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "revision": revision,
                "text": message_text,
                "source": "集成测试来源",
                "published_at": "2026-12-07T01:00:00+00:00",
            },
            ensure_ascii=False,
        )
    }


async def age_pending(resources: IngestionResources, entry_id: str) -> None:
    # Simulate an abandoned consumer without a 60-second wall-clock sleep.
    await resources.redis.xclaim(
        resources.stream,
        resources.group,
        "abandoned-test-consumer",
        min_idle_time=0,
        message_ids=[entry_id],
        idle=60_001,
        justid=True,
    )


async def test_duplicate_revisions_and_source_state_survive_repository_recreation(ingestion):
    resources = ingestion
    chat_id = -1001234567890
    repo = resources.repository
    await repo.upsert_source(chat_id, "测试频道", None, "channel", True)
    original = incoming(chat_id=chat_id)
    edited = incoming(
        chat_id=chat_id, revision="2026-12-07T01:02:00+00:00", message_text="修订后的原文"
    )
    for fields in (original, original, edited, edited):
        await process_message(fields, resources.sessions)

    messages = await repo.messages()
    assert messages["total"] == 2
    assert {item["text"] for item in messages["items"]} == {"原文：示例消息", "修订后的原文"}
    assert (await repo.list_sources())[0]["message_count"] == 1

    fresh = SourceRepository(Settings(_env_file=None), engine=resources.engine)
    assert await fresh.enabled_chat_ids() == {chat_id}
    await fresh.set_source_enabled(chat_id, False)
    assert await repo.enabled_chat_ids() == set()
    await repo.set_source_enabled(chat_id, True)
    assert await fresh.enabled_chat_ids() == {chat_id}
    await fresh.disable_all_sources()
    assert (await repo.list_sources())[0]["enabled"] is False
    assert (await repo.messages())["total"] == 2


async def test_message_cursor_filtering_and_live_events_exclude_demo(ingestion):
    resources = ingestion
    first_chat, second_chat = -1001234567890, -1009876543210
    for number, chat_id in enumerate((first_chat, second_chat, first_chat, second_chat), 1):
        await process_message(incoming(message_id=number, chat_id=chat_id), resources.sessions)

    first_page = await resources.repository.messages(limit=2)
    second_page = await resources.repository.messages(
        limit=2, before_id=int(first_page["next_cursor"])
    )
    first_ids = {item["id"] for item in first_page["items"]}
    second_ids = {item["id"] for item in second_page["items"]}
    assert first_page["total"] == second_page["total"] == 4
    assert len(first_ids | second_ids) == 4
    assert not first_ids & second_ids
    assert second_page["next_cursor"] is None

    filtered = await resources.repository.messages(limit=1, chat_id=first_chat)
    filtered_next = await resources.repository.messages(
        limit=1, chat_id=first_chat, before_id=int(filtered["next_cursor"])
    )
    assert filtered["total"] == filtered_next["total"] == 2
    assert filtered_next["next_cursor"] is None
    assert {row["chat_id"] for row in filtered["items"] + filtered_next["items"]} == {
        str(first_chat)
    }
    assert filtered["items"][0]["id"] != filtered_next["items"][0]["id"]
    assert (await resources.repository.messages(chat_id=-999))["items"] == []

    records = [
        (int(first_page["items"][0]["id"]), "demo", "离线演示"),
        (int(first_page["items"][1]["id"]), "live", "真实模型记录"),
    ]
    async with resources.sessions.begin() as session:
        for raw_id, mode, title in records:
            await session.execute(
                insert(AnalysisRecord).values(
                    raw_message_id=raw_id,
                    mode=mode,
                    payload={"content": {"title": title, "summary": "测试记录"}},
                )
            )
    events = await resources.repository.events()
    assert events["total"] == 1
    assert [item["title"] for item in events["items"]] == ["真实模型记录"]


async def test_failed_commit_stays_pending_and_lost_ack_replay_is_idempotent(
    ingestion, monkeypatch
):
    resources = ingestion
    entry_id = await resources.redis.xadd(resources.stream, incoming())

    class FailingCommitSession(Session):
        pass

    def reject_commit(_session):
        raise RuntimeError("simulated database commit failure")

    event.listen(FailingCommitSession, "before_commit", reject_commit)
    failing_sessions = async_sessionmaker(
        resources.engine, class_=AsyncSession, sync_session_class=FailingCommitSession
    )
    original_ack = resources.redis.xack
    ack_calls = 0

    async def ack_after_commit(*args, **kwargs):
        nonlocal ack_calls
        # A separate database transaction must see the row before ACK is attempted.
        assert (await resources.repository.messages())["total"] == 1
        ack_calls += 1
        if ack_calls == 1:
            raise RedisConnectionError("simulated connection loss before acknowledgement")
        return await original_ack(*args, **kwargs)

    monkeypatch.setattr(resources.redis, "xack", ack_after_commit)
    try:
        assert (
            await consume_once(
                resources.redis,
                failing_sessions,
                resources.stream,
                resources.group,
                "first-consumer",
            )
            == 1
        )
    finally:
        event.remove(FailingCommitSession, "before_commit", reject_commit)
    assert ack_calls == 0
    assert (await resources.repository.messages())["total"] == 0
    assert (await resources.redis.xpending(resources.stream, resources.group))["pending"] == 1

    await age_pending(resources, entry_id)
    with pytest.raises(RedisConnectionError, match="simulated connection loss"):
        await consume_once(
            resources.redis,
            resources.sessions,
            resources.stream,
            resources.group,
            "second-consumer",
        )
    assert (await resources.repository.messages())["total"] == 1
    assert (await resources.redis.xpending(resources.stream, resources.group))["pending"] == 1

    await age_pending(resources, entry_id)
    assert (
        await consume_once(
            resources.redis, resources.sessions, resources.stream, resources.group, "third-consumer"
        )
        == 1
    )
    assert ack_calls == 2
    assert (await resources.repository.messages())["total"] == 1
    assert (await resources.redis.xpending(resources.stream, resources.group))["pending"] == 0


async def test_invalid_entry_is_preserved_in_dead_letters_without_blocking_valid_entry(ingestion):
    resources = ingestion
    invalid_fields = {"message": "{not valid json", "origin": "isolated-test"}
    invalid_id = await resources.redis.xadd(resources.stream, invalid_fields)
    await resources.redis.xadd(resources.stream, incoming(message_id=2))

    assert (
        await consume_once(
            resources.redis, resources.sessions, resources.stream, resources.group, "test-consumer"
        )
        == 2
    )
    dead_entries = await resources.redis.xrange(f"{resources.stream}:dead")
    assert len(dead_entries) == 1
    dead = dead_entries[0][1]
    assert dead["entry_id"] == invalid_id
    assert dead["reason"] == "invalid_message"
    assert json.loads(dead["fields"]) == invalid_fields
    assert (await resources.repository.messages())["total"] == 1
    assert (await resources.redis.xpending(resources.stream, resources.group))["pending"] == 0


async def test_ad_filter_counts_and_keyset_cursors_respect_chat_scope(ingestion):
    resources = ingestion
    first_chat, second_chat = -10010, -10020
    ad = "加入VIP付费群，私信客服开通会员。"
    news = "公司公布季度营收，同比增长10%。"
    entries = [
        (first_chat, news),
        (first_chat, ad),
        (second_chat, ad),
        (first_chat, news),
        (first_chat, ad),
        (second_chat, news),
        (first_chat, news),
    ]
    for number, (chat_id, message_text) in enumerate(entries, 1):
        await process_message(
            incoming(number, chat_id, message_text=message_text), resources.sessions
        )
    for mode, expected_total in [("exclude", 3), ("all", 5), ("only", 2)]:
        seen = []
        before_id = None
        while True:
            page = await resources.repository.messages(
                limit=1, before_id=before_id, chat_id=first_chat, ad_filter=mode
            )
            assert page["total"] == expected_total
            assert page["unfiltered_total"] == 5
            assert page["ad_total"] == 2
            assert page["ad_filter"] == mode
            assert len(page["items"]) == 1
            item = page["items"][0]
            seen.append(int(item["id"]))
            assert item["chat_id"] == str(first_chat)
            assert item["is_ad"] == bool(item["ad_reasons"])
            if mode != "all":
                assert item["is_ad"] is (mode == "only")
            if page["next_cursor"] is None:
                break
            before_id = int(page["next_cursor"])
        assert len(seen) == len(set(seen)) == expected_total
        assert seen == sorted(seen, reverse=True)
    default = await resources.repository.messages()
    assert default["ad_filter"] == "exclude"
    assert (default["total"], default["ad_total"], default["unfiltered_total"]) == (4, 3, 7)
    empty = await resources.repository.messages(chat_id=-999, ad_filter="only")
    assert (empty["total"], empty["ad_total"], empty["unfiltered_total"]) == (0, 0, 0)
    assert empty["items"] == [] and empty["next_cursor"] is None


async def test_ad_classification_uses_stored_original_and_preserves_edit_revisions(ingestion):
    resources = ingestion
    news = "美联储发布利率声明。"
    ad = "扫码加入VIP付费群，私信客服。"
    for revision, message_text in [
        ("original", news),
        ("original", ad),
        ("edited-v1", ad),
        ("edited-v1", news),
    ]:
        await process_message(
            incoming(revision=revision, message_text=message_text), resources.sessions
        )
    result = await resources.repository.messages(ad_filter="all")
    assert (result["total"], result["ad_total"]) == (2, 1)
    records = {item["revision"]: item for item in result["items"]}
    assert records["original"]["text"] == news and records["original"]["is_ad"] is False
    assert records["edited-v1"]["text"] == ad and records["edited-v1"]["is_ad"] is True
    async with resources.sessions() as session:
        classifications = (await session.scalars(select(MessageAdClassification))).all()
    assert len(classifications) == 2
    assert all(row.rule_version == RULE_VERSION for row in classifications)


async def test_history_backfill_is_bounded_idempotent_and_preserves_raw_and_sources(ingestion):
    resources = ingestion
    texts = [
        "加入VIP付费群，私信客服。",
        "央行公布利率。",
        "使用我的邀请码注册领取返佣。",
        "免费财经读书群欢迎加入。",
        "点击查看财报：https://news.example/report",
    ]
    await resources.repository.upsert_source(-1001234567890, "保留来源", None, "channel", True)
    ids = []
    async with resources.sessions.begin() as session:
        for number, message_text in enumerate(texts, 1):
            # Insert legacy rows directly, bypassing the new worker classifier.
            values = IncomingMessage.model_validate_json(
                incoming(number, message_text=message_text)["message"]
            )
            ids.append(
                await session.scalar(
                    insert(RawMessage).values(**values.model_dump()).returning(RawMessage.id)
                )
            )
        await session.execute(
            insert(MessageAdClassification).values(
                raw_message_id=ids[0], is_ad=False, reasons=[], rule_version="old-rule"
            )
        )
        await session.execute(
            insert(MessageAdClassification).values(
                raw_message_id=ids[1], is_ad=False, reasons=[], rule_version=RULE_VERSION
            )
        )
    async with resources.sessions() as session:
        unchanged_time = await session.scalar(
            select(MessageAdClassification.classified_at).where(
                MessageAdClassification.raw_message_id == ids[1]
            )
        )
    assert await backfill_ad_classifications(resources.engine, batch_size=2) == 4
    assert await backfill_ad_classifications(resources.engine, batch_size=2) == 0
    result = await resources.repository.messages(ad_filter="all")
    assert result["total"] == 5 and result["ad_total"] == 2
    assert [item["text"] for item in reversed(result["items"])] == texts
    assert (await resources.repository.list_sources())[0]["enabled"] is True
    async with resources.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MessageAdClassification)) == 5
        assert (
            await session.scalar(
                select(MessageAdClassification.classified_at).where(
                    MessageAdClassification.raw_message_id == ids[1]
                )
            )
            == unchanged_time
        )


async def test_classification_failure_rolls_back_raw_and_ack_waits_for_both_tables(
    ingestion, monkeypatch
):
    resources = ingestion
    entry_id = await resources.redis.xadd(
        resources.stream, incoming(message_text="加入VIP付费群，私信客服。")
    )

    def fail_classification(_text):
        raise RuntimeError("synthetic classifier failure")

    monkeypatch.setattr("smell.worker.classify_message", fail_classification)
    await consume_once(
        resources.redis, resources.sessions, resources.stream, resources.group, "failure"
    )
    assert (await resources.repository.messages(ad_filter="all"))["total"] == 0
    async with resources.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MessageAdClassification)) == 0
    assert (await resources.redis.xpending(resources.stream, resources.group))["pending"] == 1
    monkeypatch.setattr("smell.worker.classify_message", classify_message)
    original_ack = resources.redis.xack

    async def observe_ack(*args, **kwargs):
        # A separate transaction sees both the raw original and its derived label.
        page = await resources.repository.messages(ad_filter="all")
        assert page["total"] == page["ad_total"] == 1
        assert page["items"][0]["is_ad"] is True
        return await original_ack(*args, **kwargs)

    monkeypatch.setattr(resources.redis, "xack", observe_ack)
    await age_pending(resources, entry_id)
    await consume_once(
        resources.redis, resources.sessions, resources.stream, resources.group, "recovery"
    )
    assert (await resources.redis.xpending(resources.stream, resources.group))["pending"] == 0


async def test_message_preferences_persist_and_control_only_implicit_ad_view(ingestion):
    resources = ingestion
    repository = resources.repository
    defaults = {"filter_ads": True, "refresh_interval_seconds": 20}
    assert await repository.get_message_preferences() == defaults
    async with resources.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MessagePreferences)) == 0
    await process_message(incoming(message_text="加入VIP付费群，私信客服。"), resources.sessions)
    await process_message(incoming(2, message_text="公司公布季度财报。"), resources.sessions)
    assert (await repository.messages())["total"] == 1
    saved = {"filter_ads": False, "refresh_interval_seconds": 0}
    assert await repository.save_message_preferences(**saved) == saved
    # A new repository has no in-memory preference cache and reads the committed singleton.
    reloaded = SourceRepository(Settings(_env_file=None), engine=resources.engine)
    assert await reloaded.get_message_preferences() == saved
    implicit = await reloaded.messages()
    assert implicit["ad_filter"] == "all" and implicit["total"] == 2
    assert (await reloaded.messages(ad_filter="exclude"))["total"] == 1
    assert (await reloaded.messages(ad_filter="only"))["total"] == 1
    assert await reloaded.save_message_preferences(**defaults) == defaults
    assert (await repository.messages())["ad_filter"] == "exclude"
    assert (await repository.messages(ad_filter="all"))["total"] == 2
    async with resources.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(MessagePreferences)) == 1
        assert await session.scalar(select(func.count()).select_from(RawMessage)) == 2
