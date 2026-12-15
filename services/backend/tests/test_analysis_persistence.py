"""Opt-in isolated PostgreSQL tests; provider calls are always fakes."""

import asyncio
import os
from datetime import timedelta
from types import SimpleNamespace

import pytest
import pytest_asyncio
from pydantic import SecretStr
from sqlalchemy import func, insert, select, text, update
from test_ingestion import ingestion as ingestion_fixture

from smell.analysis.models import (
    AnalysisBase,
    AnalysisEvent,
    AnalysisMessageLink,
    AnalysisPreferences,
    AnalysisUsageCall,
)
from smell.analysis.schemas import AnalysisOutput, AnalysisResult, BatchAnalysis
from smell.analysis.store import AnalysisStore, budget_day, utcnow
from smell.analysis.worker import execute_lane
from smell.analysis.workflow import AnalysisWorkflowError
from smell.db import RawMessage
from smell.model_settings import ModelSettingsError, ModelValues

pytestmark = pytest.mark.skipif(
    os.environ.get("SMELL_RUN_INTEGRATION") != "1", reason="Opt-in isolated PostgreSQL tests only."
)
URGENT = "BTC交易所遭黑客攻击，资金被盗100万美元。"
NORMAL = "英伟达公布季度财报，营收增长20%。"
LOW = "比特币科普：区块链术语学习笔记。"
ingestion = ingestion_fixture


@pytest_asyncio.fixture
async def analysis(ingestion):
    async with ingestion.engine.begin() as connection:
        await connection.run_sync(AnalysisBase.metadata.create_all)
    ingestion.store = AnalysisStore(ingestion.engine)
    yield ingestion


async def add_raw(resources, content, number=1, *, age=None, chat_id=-100001):
    async with resources.sessions.begin() as session:
        return await session.scalar(
            insert(RawMessage)
            .values(
                chat_id=chat_id,
                message_id=number,
                revision="original",
                text=content,
                source="隔离测试来源",
                published_at=utcnow() - (age or timedelta()),
            )
            .returning(RawMessage.id)
        )


async def enable(store, budget=30_000, enabled=True, **routing):
    return await store.save_preferences(
        enabled=enabled, daily_token_budget=budget, notifications_enabled=True, **routing
    )


async def make_due(resources):
    async with resources.sessions.begin() as session:
        await session.execute(update(AnalysisEvent).values(due_at=utcnow() - timedelta(seconds=1)))


def result_for(items, *, usage=True):
    return BatchAnalysis(
        results=[
            AnalysisOutput(
                event_id=item.event_id,
                result=AnalysisResult(
                    title="隔离测试分析结果",
                    summary="仅为测试结果，消息尚未核验。",
                    sentiment="uncertain",
                    importance=80,
                    confidence=40,
                    horizon="short",
                    impacts=[],
                    evidence=[item.text[:50]],
                    risks=["尚未核验"],
                ),
            )
            for item in items
        ],
        usage_input_tokens=12 if usage else None,
        usage_output_tokens=34 if usage else None,
    )


def configured_models():
    return SimpleNamespace(
        resolve=lambda profile_id: SimpleNamespace(
            profile_id=profile_id or "legacy",
            credential_version="test-v1",
            values=ModelValues(
                model_name="fake-model", api_key=SecretStr("fake-key"), enabled=True
            ),
        )
    )


async def test_activation_watermark_dedup_skips_and_reenable_never_backfill(analysis):
    resources, store = analysis, analysis.store
    await add_raw(resources, "BTC旧消息涨幅1%。", 1)
    await enable(store)
    await add_raw(resources, NORMAL, 2)
    await add_raw(
        resources, "转发：" + NORMAL + "\n来源：https://source.example/news", 3, chat_id=-100002
    )
    await add_raw(resources, NORMAL.replace("20%", "21%"), 4)
    await add_raw(resources, "加入VIP付费群，私信客服开通会员。", 5)
    await add_raw(resources, "今天晚饭吃什么？", 6)
    assert await store.scan() == 5
    assert await store.scan() == 0
    page = await store.events(limit=1)
    assert page["total"] == 1 and page["next_cursor"] is None
    detail = await store.event(int(page["items"][0]["id"]))
    assert detail["message_count"] == 3 and detail["source_count"] == 2
    assert detail["raw_text"] == NORMAL and not detail["sources_has_more"]
    usage = await store.usage()
    assert usage["duplicate_messages"] == 1 and usage["skipped_messages"] == 2
    await enable(store, enabled=False)
    await add_raw(resources, "ETH关闭期间消息上涨2%。", 7)
    await enable(store)
    assert await store.scan() == 0
    async with resources.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(RawMessage)) == 7
        assert await session.scalar(select(func.count()).select_from(AnalysisMessageLink)) == 3
        assert all(
            event.status == "cancelled" for event in await session.scalars(select(AnalysisEvent))
        )


async def test_atomic_budget_reservations_prevent_concurrent_overspend(analysis, monkeypatch):
    resources, store = analysis, analysis.store
    await enable(store, 10_000)
    await add_raw(resources, URGENT, 1)
    await add_raw(resources, NORMAL, 2)
    await store.scan()
    await make_due(resources)
    monkeypatch.setattr("smell.analysis.store.estimate_input_tokens", lambda items, **kwargs: 6000)
    urgent, regular = await asyncio.gather(store.reserve(True), store.reserve(False))
    assert sum(item is not None for item in [urgent, regular]) == 1
    usage = await store.usage()
    assert usage["reserved_tokens"] == 7600
    assert usage["total_accounted_tokens"] <= usage["budget_tokens"]
    assert usage["consumed_tokens"] == 0


async def test_urgent_reserve_and_hard_total_cap_notify_without_fake_success(analysis, monkeypatch):
    resources, store = analysis, analysis.store
    await enable(store)
    await add_raw(resources, NORMAL, 1)
    await add_raw(resources, URGENT, 2)
    await store.scan()
    await make_due(resources)
    monkeypatch.setattr("smell.analysis.store.estimate_input_tokens", lambda items, **kwargs: 4000)
    async with resources.sessions.begin() as session:
        session.add(
            AnalysisUsageCall(
                budget_day=budget_day(),
                urgency="normal",
                event_ids=[],
                reserved_tokens=24000,
                charged_tokens=24000,
                status="completed",
                estimated=False,
            )
        )
    assert await store.reserve(False) is None  # Normal work cannot borrow the last 20%.
    urgent = await store.reserve(True)
    assert urgent is not None
    await store.finish(urgent["call_id"], error="固定安全测试错误")
    await add_raw(resources, URGENT.replace("100", "101"), 3)
    await store.scan()
    await make_due(resources)
    assert await store.reserve(True) is None  # Urgent work also respects the total cap.
    usage = await store.usage()
    assert usage["consumed_tokens"] == 29600 and usage["remaining_tokens"] == 400
    notices = await store.notifications()
    assert len(notices["items"]) == 2
    assert all("尚未核验" in item["message"] for item in notices["items"])
    assert any("预算不足" in item["message"] for item in notices["items"])


async def test_crash_recovery_retains_reservation_without_automatic_retry(analysis):
    resources, store = analysis, analysis.store
    await enable(store)
    await add_raw(resources, URGENT)
    await store.scan()
    await make_due(resources)
    reserved = await store.reserve(True)
    before = await store.usage()
    assert reserved and before["reserved_tokens"] > 0
    restarted = AnalysisStore(resources.engine)
    assert await restarted.recover_interrupted() == 1
    assert await restarted.recover_interrupted() == 0
    after = await restarted.usage()
    assert after["consumed_tokens"] == before["reserved_tokens"]
    assert after["reserved_tokens"] == 0 and after["estimated_tokens"] > 0
    assert await restarted.reserve(True) is None
    event_id = int((await restarted.events())["items"][0]["id"])
    assert (await restarted.event(event_id))["status"] == "failed"
    await restarted.retry(event_id)
    retry = await restarted.reserve(True)
    assert retry and retry["call_id"] != reserved["call_id"]
    await restarted.finish(retry["call_id"], result=result_for(retry["items"]))
    notices = await restarted.notifications()
    assert len(notices["items"]) == 1 and "测试分析结果" in notices["items"][0]["message"]
    notice_id = int(notices["items"][0]["id"])
    assert (await restarted.read_notification(notice_id))["read_at"]
    assert (await AnalysisStore(resources.engine).notifications())["unread_count"] == 0
    # Replayed completion cannot charge or notify a second time.
    charged = (await store.usage())["consumed_tokens"]
    await restarted.finish(retry["call_id"], result=result_for(retry["items"]))
    assert (await store.usage())["consumed_tokens"] == charged


async def test_urgent_lane_does_not_wait_for_inflight_regular_request(analysis, monkeypatch):
    resources, store = analysis, analysis.store
    await enable(store)
    await add_raw(resources, NORMAL, 1)
    await add_raw(resources, URGENT, 2)
    await store.scan()
    await make_due(resources)
    normal_started, release_normal = asyncio.Event(), asyncio.Event()
    active, high_water = 0, 0

    async def provider(items, values, **kwargs):
        nonlocal active, high_water
        active += 1
        high_water = max(active, high_water)
        if items[0].text == NORMAL:
            normal_started.set()
            await release_normal.wait()
        active -= 1
        return result_for(items)

    monkeypatch.setattr("smell.analysis.worker.analyze_batch", provider)
    regular = asyncio.create_task(execute_lane(store, configured_models(), False))
    await asyncio.wait_for(normal_started.wait(), 2)
    await asyncio.wait_for(execute_lane(store, configured_models(), True), 2)
    assert not regular.done() and high_water == 2
    assert (await store.notifications())["unread_count"] == 1
    release_normal.set()
    await regular
    usage = await store.usage()
    assert usage["calls_completed"] == 2
    assert usage["consumed_tokens"] == 92 and usage["input_tokens"] == 24
    assert usage["output_tokens"] == 68 and usage["estimated_tokens"] == 0


async def test_batch_delays_stale_messages_and_model_opt_out(analysis, monkeypatch):
    resources, store = analysis, analysis.store
    await enable(store)
    await add_raw(resources, NORMAL, 1)
    await add_raw(resources, LOW, 2)
    await add_raw(resources, URGENT, 3, age=timedelta(hours=3))
    await add_raw(resources, URGENT.replace("100", "101"), 4, age=timedelta(hours=25))
    await store.scan()
    assert await store.reserve(True) is None
    assert await store.reserve(False) is None
    async with resources.sessions() as session:
        events = list(await session.scalars(select(AnalysisEvent).order_by(AnalysisEvent.id)))
        assert [event.urgency for event in events] == ["normal", "normal"]
        assert (events[0].due_at - events[0].created_at).total_seconds() == 600
        assert (await store.usage())["skipped_messages"] == 2
    await add_raw(resources, URGENT.replace("100", "102"), 5)
    await store.scan()
    forbidden = SimpleNamespace(
        resolve=lambda profile_id: SimpleNamespace(
            profile_id=profile_id or "legacy",
            credential_version="test-v1",
            values=ModelValues(model_name="fake", api_key=SecretStr("x"), enabled=False),
        )
    )

    async def no_provider(*args, **kwargs):
        raise AssertionError("disabled model must not be called")

    monkeypatch.setattr("smell.analysis.worker.analyze_batch", no_provider)
    await execute_lane(store, forbidden, True)
    assert (await store.notifications())["unread_count"] == 1
    assert (await store.usage())["total_accounted_tokens"] == 0
    async with resources.sessions.begin() as session:
        await session.execute(
            update(AnalysisEvent).values(created_at=utcnow() - timedelta(hours=25))
        )
    await store.expire_stale()
    assert (await store.status(True))["queue"]["pending"] == 0


async def test_advisory_owner_lock_is_exclusive_and_released(analysis):
    # Use an isolated key rather than interfering with any running real scheduler.
    key = abs(hash(analysis.stream)) % 1_000_000_000
    async with analysis.engine.connect() as owner, analysis.engine.connect() as other:
        assert await owner.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
        assert not await other.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
        await owner.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
        assert await other.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
        await other.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})


async def test_failed_and_unknown_usage_calls_charge_reservation_and_require_explicit_retry(
    analysis, monkeypatch
):
    resources, store = analysis, analysis.store
    await enable(store)
    await add_raw(resources, URGENT)
    await store.scan()
    await make_due(resources)
    calls = 0

    async def failure(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise AnalysisWorkflowError(
            "fake_failure",
            "private-provider-response",
            usage_input_tokens=10,
            usage_output_tokens=20,
        )

    monkeypatch.setattr("smell.analysis.worker.analyze_batch", failure)
    await execute_lane(store, configured_models(), True)
    first = await store.usage()
    assert first["calls_failed"] == 1 and first["estimated_tokens"] == 0
    assert first["consumed_tokens"] == 30
    assert first["input_tokens"] == 10 and first["output_tokens"] == 20
    await execute_lane(store, configured_models(), True)
    assert calls == 1  # The scheduler never retries an automatically failed attempt.
    event = (await store.events())["items"][0]
    assert event["status"] == "failed" and "private-provider-response" not in event["error"]
    await store.retry(int(event["id"]))

    async def no_usage(items, *args, **kwargs):
        return result_for(items, usage=False)

    monkeypatch.setattr("smell.analysis.worker.analyze_batch", no_usage)
    await execute_lane(store, configured_models(), True)
    second = await store.usage()
    assert second["calls_completed"] == 1
    assert second["estimated_tokens"] == second["consumed_tokens"] - 30 > 0
    assert (await store.events())["items"][0]["status"] == "completed"


async def test_routing_and_key_versions_have_separate_usage_but_one_shared_budget(
    analysis, monkeypatch
):
    resources, store = analysis, analysis.store
    await enable(store, normal_profile_id="normal-a", urgent_profile_id="urgent-b")
    versions = {"normal-a": "a-v1", "urgent-b": "b-v1"}

    def resolve(profile_id):
        return SimpleNamespace(
            profile_id=profile_id,
            credential_version=versions[profile_id],
            values=ModelValues(
                model_name=f"model-{profile_id}", api_key=SecretStr("fake"), enabled=True
            ),
        )

    async def provider(items, values, **kwargs):
        expected = "model-urgent-b" if "黑客" in items[0].text else "model-normal-a"
        assert values.model_name == expected
        return result_for(items)

    monkeypatch.setattr("smell.analysis.worker.analyze_batch", provider)
    models = SimpleNamespace(resolve=resolve)
    await add_raw(resources, NORMAL, 1)
    await add_raw(resources, URGENT, 2)
    await store.scan()
    await make_due(resources)
    await asyncio.gather(execute_lane(store, models, True), execute_lane(store, models, False))
    versions["normal-a"] = "a-v2"
    await add_raw(resources, NORMAL.replace("20%", "22%"), 3)
    await store.scan()
    await make_due(resources)
    await execute_lane(store, models, False)
    old_key, new_key, other = await asyncio.gather(
        store.usage("normal-a", "a-v1"),
        store.usage("normal-a", "a-v2"),
        store.usage("urgent-b", "b-v1"),
    )
    assert (
        old_key["consumed_tokens"] == new_key["consumed_tokens"] == other["consumed_tokens"] == 46
    )
    assert old_key["total_accounted_tokens"] == new_key["total_accounted_tokens"] == 138
    async with resources.sessions.begin() as session:
        calls = list(
            await session.scalars(select(AnalysisUsageCall).order_by(AnalysisUsageCall.id))
        )
        assert {call.model_name for call in calls} == {"model-normal-a", "model-urgent-b"}
        # Deleted profiles/rotated keys still consume the shared day's allowance.
        session.add(
            AnalysisUsageCall(
                budget_day=budget_day(),
                urgency="urgent",
                event_ids=[],
                reserved_tokens=29362,
                charged_tokens=29362,
                status="completed",
                estimated=False,
                profile_id="deleted-profile",
                credential_version="deleted-key",
                model_name="old",
            )
        )
    versions["urgent-b"] = "b-v2"
    await add_raw(resources, URGENT.replace("100", "103"), 4)
    await store.scan()
    await make_due(resources)
    await execute_lane(store, models, True)
    new_key = await store.usage("urgent-b", "b-v2")
    assert new_key["consumed_tokens"] == 0
    assert new_key["total_accounted_tokens"] == 29500 and new_key["remaining_tokens"] == 500
    assert (await store.usage("deleted-profile", "deleted-key"))["consumed_tokens"] == 29362


@pytest.mark.parametrize("change", ["rotate", "disable", "delete", "default_changed"])
async def test_profile_changes_after_reservation_do_not_send_or_charge(
    analysis, monkeypatch, change
):
    resources, store = analysis, analysis.store
    await enable(store)
    await add_raw(resources, URGENT)
    await store.scan()
    await make_due(resources)
    resolutions = 0

    def resolve(profile_id):
        nonlocal resolutions
        resolutions += 1
        if resolutions > 1 and change == "delete":
            raise ModelSettingsError("profile_missing", "private-error")
        changed = resolutions > 1
        return SimpleNamespace(
            profile_id="replacement" if changed and change == "default_changed" else "legacy",
            credential_version="v2" if changed and change == "rotate" else "v1",
            values=ModelValues(
                model_name="fake",
                api_key=SecretStr("fake"),
                enabled=not (changed and change == "disable"),
            ),
        )

    async def forbidden(*args, **kwargs):
        raise AssertionError("changed configuration must not issue a provider request")

    monkeypatch.setattr("smell.analysis.worker.analyze_batch", forbidden)
    await execute_lane(store, SimpleNamespace(resolve=resolve), True)
    usage = await store.usage()
    assert usage["consumed_tokens"] == usage["reserved_tokens"] == 0
    assert (await store.events())["items"][0]["status"] == "cancelled"
    assert (await store.notifications())["unread_count"] == 1
    async with resources.sessions() as session:
        call = await session.scalar(select(AnalysisUsageCall))
        assert call.profile_id == "legacy" and call.credential_version == "v1"
        assert call.charged_tokens == 0


async def test_urgent_without_override_follows_normal_profile(analysis, monkeypatch):
    resources, store = analysis, analysis.store
    await enable(store, normal_profile_id="selected-normal", urgent_profile_id=None)
    await add_raw(resources, URGENT)
    await store.scan()
    await make_due(resources)
    resolved = []

    def resolve(profile_id):
        resolved.append(profile_id)
        return SimpleNamespace(
            profile_id=profile_id or "wrong-default",
            credential_version="v1",
            values=ModelValues(model_name="test", api_key=SecretStr("fake"), enabled=True),
        )

    async def provider(items, values, **kwargs):
        return result_for(items)

    monkeypatch.setattr("smell.analysis.worker.analyze_batch", provider)
    await execute_lane(store, SimpleNamespace(resolve=resolve), True)
    assert resolved == ["selected-normal", "selected-normal"]
    async with resources.sessions() as session:
        call = await session.scalar(select(AnalysisUsageCall))
        assert call.profile_id == "selected-normal" and call.status == "completed"


async def test_backfill_filters_deduplicates_caps_new_events_and_preserves_watermark(analysis):
    resources, store = analysis, analysis.store
    for number in range(1, 16):
        await add_raw(resources, f"英伟达营收增长{number}%。", number, age=timedelta(hours=72))
    await add_raw(resources, "转发：英伟达营收增长15%。", 16, age=timedelta(hours=72))
    await add_raw(resources, "加入VIP付费群，私信客服。", 17, age=timedelta(hours=72))
    await add_raw(resources, "今晚吃什么？", 18, age=timedelta(hours=72))
    await enable(store)
    async with resources.sessions() as session:
        watermark = (await session.get(AnalysisPreferences, 1)).watermark
    assert (await store.backfill(hours=24))["scanned"] == 0
    first = await store.backfill()
    assert {key: first[key] for key in ("scanned", "queued", "duplicates", "filtered")} == {
        "scanned": 13,
        "queued": 10,
        "duplicates": 1,
        "filtered": 2,
    }
    assert first["has_more"] and first["next_cursor"] == "6"
    second = await store.backfill(cursor=int(first["next_cursor"]))
    assert second["queued"] == second["scanned"] == 5
    assert not second["has_more"] and second["next_cursor"] is None
    replay = await store.backfill()
    assert replay["queued"] == replay["duplicates"] == 0 and replay["already_linked"] == 16
    assert (await store.usage())["total_accounted_tokens"] == 0
    async with resources.sessions() as session:
        assert (await session.get(AnalysisPreferences, 1)).watermark == watermark
        assert await session.scalar(select(func.count()).select_from(RawMessage)) == 18
        events = list(await session.scalars(select(AnalysisEvent)))
        assert len(events) == 15
        assert all(event.urgency == "normal" and event.due_at <= utcnow() for event in events)
    assert all(item["is_backfill"] for item in (await store.events())["items"])


async def test_backfill_scans_at_most_100_and_cursor_covers_filtered_messages(analysis):
    resources, store = analysis, analysis.store
    async with resources.sessions.begin() as session:
        await session.execute(
            insert(RawMessage),
            [
                {
                    "chat_id": -100001,
                    "message_id": number,
                    "revision": "original",
                    "text": "今晚吃什么？",
                    "source": "隔离测试来源",
                    "published_at": utcnow() - timedelta(days=60),
                }
                for number in range(1, 106)
            ],
        )
    await enable(store)
    assert (await store.backfill(hours=720))["scanned"] == 0
    page = await store.backfill(hours=None)
    assert page["scanned"] == page["filtered"] == 100
    assert page["next_cursor"] == "6" and page["has_more"]
    page = await store.backfill(hours=None, cursor=int(page["next_cursor"]))
    assert page["scanned"] == 5 and not page["has_more"]
    assert (await store.events())["total"] == 0


async def test_backfill_concurrency_reuses_failed_history_without_retrying(analysis):
    resources, store = analysis, analysis.store
    await add_raw(resources, NORMAL, 1, age=timedelta(days=30))
    await add_raw(resources, "转发：" + NORMAL, 2, age=timedelta(days=30))
    await enable(store)
    first, second = await asyncio.gather(store.backfill(hours=None), store.backfill(hours=None))
    assert first["queued"] + second["queued"] == 1
    assert first["duplicates"] + second["duplicates"] == 1
    assert first["already_linked"] + second["already_linked"] == 2
    reserved = await store.reserve(False)
    assert reserved is not None and reserved["items"][0].published_at < utcnow() - timedelta(
        days=29
    )
    await store.finish(reserved["call_id"], error="固定测试错误")
    await add_raw(resources, NORMAL, 3, age=timedelta(days=30))
    assert await store.scan() == 1  # Auto skips old age but advances its own watermark.
    counts = await store.backfill(hours=None)
    assert counts["queued"] == 0 and counts["duplicates"] == 1
    assert (await store.events())["total"] == 1
    assert (await store.events())["items"][0]["status"] == "failed"
    assert await store.reserve(False) is None
    assert (await store.notifications())["unread_count"] == 0


async def test_backfill_does_not_steal_fresh_urgent_or_merge_it_into_old_manual_event(analysis):
    resources, store = analysis, analysis.store
    old_id = await add_raw(resources, URGENT, 1, age=timedelta(days=10))
    await enable(store)
    await add_raw(resources, URGENT, 2)
    manual = await store.backfill(hours=None)
    assert manual["scanned"] == manual["queued"] == 1  # Fresh ID is above watermark.
    assert await store.scan() == 1
    events = (await store.events())["items"]
    assert len(events) == 2
    assert {item["urgency"] for item in events} == {"normal", "urgent"}
    # A nonmanual queued event with an old publication still expires; manual history does not.
    async with resources.sessions.begin() as session:
        session.add(
            AnalysisEvent(
                representative_raw_id=old_id,
                dedup_key="expired-auto-control",
                urgency="normal",
                reason="自动排队线索",
                status="pending",
                created_at=utcnow(),
                due_at=utcnow(),
            )
        )
    await make_due(resources)
    ordinary, urgent = await store.reserve(False), await store.reserve(True)
    assert ordinary and len(ordinary["items"]) == 1
    assert urgent and len(urgent["items"]) == 1
    await store.finish(ordinary["call_id"], result=result_for(ordinary["items"]))
    await store.finish(urgent["call_id"], result=result_for(urgent["items"]))
    assert (await store.notifications())["unread_count"] == 1
    states = (await store.events())["items"]
    assert sum(item["status"] == "cancelled" for item in states) == 1
    assert sum(item["is_backfill"] and item["status"] == "completed" for item in states) == 1


async def test_backfill_shares_existing_budget_preserves_urgent_reserve_and_expires(analysis):
    resources, store = analysis, analysis.store
    await add_raw(resources, NORMAL, 1, age=timedelta(days=7))
    await enable(store)
    assert (await store.backfill(hours=None))["queued"] == 1
    async with resources.sessions.begin() as session:
        session.add(
            AnalysisUsageCall(
                budget_day=budget_day(),
                urgency="normal",
                event_ids=[],
                reserved_tokens=23_000,
                charged_tokens=23_000,
                status="completed",
                estimated=False,
                profile_id="deleted-profile",
                credential_version="previous-key",
            )
        )
    assert await store.reserve(False) is None
    manual = (await store.events())["items"][0]
    assert manual["status"] == "budget_wait" and manual["is_backfill"]
    assert (await store.notifications())["unread_count"] == 0
    replay = await store.backfill(hours=None)
    assert replay["queued"] == 0 and replay["already_linked"] == 1
    usage = await store.usage()
    assert usage["total_accounted_tokens"] == 23_000
    assert usage["regular_remaining_tokens"] == 1000 and usage["remaining_tokens"] == 7000
    await add_raw(resources, URGENT, 2)
    await store.scan()
    await make_due(resources)
    urgent = await store.reserve(True)
    assert urgent is not None
    assert (await store.usage())["total_accounted_tokens"] <= 30_000
    await store.finish(urgent["call_id"], result=result_for(urgent["items"]))
    async with resources.sessions.begin() as session:
        await session.execute(
            update(AnalysisEvent)
            .where(AnalysisEvent.id == int(manual["id"]))
            .values(created_at=utcnow() - timedelta(hours=25))
        )
    await store.expire_stale()
    assert (await store.event(int(manual["id"])))["status"] == "cancelled"
    assert (await store.notifications())["unread_count"] == 1


async def test_one_hundred_messages_become_two_event_reports(analysis):
    resources, store = analysis, analysis.store
    await enable(store, budget=100_000)
    for index in range(90):
        await add_raw(resources, f"BTC现报{90000 + index}美元，上涨2%", index)
    for index in range(10):
        symbol = "NVDA" if index < 5 else "AMD"
        await add_raw(resources, f"{symbol}公布财报，营收增长{index}%", 100 + index)
    assert await store.scan() == 100
    page = await store.events()
    assert page["total"] == 2
    assert all(item["message_count"] == 5 for item in page["items"])
    assert (await store.usage())["skipped_messages"] == 90
    await make_due(resources)
    reservation = await store.reserve(False)
    assert len(reservation["items"]) == 2
    assert all(item.is_grouped for item in reservation["items"])
    assert all("报道 5" in item.text for item in reservation["items"])
    assert "增长0%" in reservation["items"][0].text and "增长4%" in reservation["items"][0].text
    await store.finish(reservation["call_id"], result=result_for(reservation["items"]))
    assert (await store.events(status="completed"))["total"] == 2


async def test_related_updates_never_append_to_sent_report(analysis):
    resources, store = analysis, analysis.store
    await enable(store, budget=100_000)
    await add_raw(resources, NORMAL)
    await store.scan()
    await make_due(resources)
    first = await store.reserve(False)
    await add_raw(resources, NORMAL.replace("20%", "21%"), 2)
    await store.scan()
    assert (await store.events())["total"] == 2
    assert first["items"][0].text == NORMAL


async def test_repeated_provider_failures_cool_down_requests(analysis):
    resources, store = analysis, analysis.store
    await enable(store, budget=100_000)
    for index in range(3):
        await add_raw(resources, URGENT.replace("100", str(100 + index)), index)
        await store.scan()
        await make_due(resources)
        reserved = await store.reserve(True)
        assert reserved
        await store.finish(reserved["call_id"], error="测试失败")
    await add_raw(resources, URGENT.replace("100", "999"), 10)
    await store.scan()
    await make_due(resources)
    assert await store.reserve(True) is None
    async with resources.sessions.begin() as session:
        await session.execute(
            update(AnalysisUsageCall).values(created_at=utcnow() - timedelta(minutes=16))
        )
    assert await store.reserve(True) is not None


async def test_reconcile_filters_old_queue_without_deleting_originals(analysis):
    resources, store = analysis, analysis.store
    await enable(store)
    raw_id = await add_raw(resources, "BTC现报100000美元，上涨2%")
    async with resources.sessions.begin() as session:
        event = AnalysisEvent(
            representative_raw_id=raw_id,
            dedup_key="old",
            urgency="urgent",
            reason="旧规则",
            status="budget_wait",
            due_at=utcnow(),
            created_at=utcnow(),
        )
        session.add(event)
        await session.flush()
        session.add(
            AnalysisMessageLink(raw_message_id=raw_id, event_id=event.id, is_duplicate=False)
        )
    await store.reconcile_queue()
    assert (await store.events())["items"][0]["status"] == "cancelled"
    async with resources.sessions() as session:
        assert await session.get(RawMessage, raw_id) is not None


async def test_legacy_known_usage_is_corrected_once(analysis):
    store = analysis.store
    async with analysis.sessions.begin() as session:
        session.add(
            AnalysisUsageCall(
                budget_day=budget_day(),
                urgency="normal",
                event_ids=[],
                reserved_tokens=10000,
                charged_tokens=10000,
                input_tokens=100,
                output_tokens=200,
                status="failed",
                estimated=True,
            )
        )
    await store.reconcile_usage()
    await store.reconcile_usage()
    usage = await store.usage()
    assert usage["consumed_tokens"] == 300 and usage["estimated_tokens"] == 0


async def test_mark_all_read_covers_unloaded_pages_and_preserves_new_notifications(analysis):
    from smell.analysis.models import AnalysisNotification

    now = utcnow()
    async with analysis.sessions.begin() as session:
        for index in range(61):
            event = AnalysisEvent(
                representative_raw_id=index + 1,
                dedup_key=str(index),
                urgency="urgent",
                reason="测试",
                status="completed",
                due_at=now,
            )
            session.add(event)
            await session.flush()
            session.add(
                AnalysisNotification(
                    event_id=event.id,
                    title="测试通知",
                    message="测试",
                    created_at=now if index < 60 else now + timedelta(minutes=1),
                )
            )
    result = await analysis.store.read_all_notifications()
    assert result["updated"] == 60
    unread = await analysis.store.notifications(unread_only=True)
    assert unread["unread_count"] == 1 and len(unread["items"]) == 1
    assert (await analysis.store.read_all_notifications())["updated"] == 0
    assert (await analysis.store.notifications(limit=100))["items"][0]["read_at"] is not None


async def test_screening_then_analysis_separate_accounting_and_frozen_group(analysis):
    from smell.analysis.schemas import ScreeningItem, ScreeningOutput

    store = analysis.store
    await enable(store, budget=200_000, screening_enabled=True)
    await add_raw(analysis, NORMAL)
    await store.scan()
    await make_due(analysis)
    assert await store.reserve(False) is None
    first = await store.reserve(False, screening=True)
    assert first
    await store.finish(
        first["call_id"],
        result=ScreeningOutput(
            decisions=[
                ScreeningItem(
                    event_id=first["items"][0].event_id,
                    priority="medium",
                    escalate=True,
                    uncertain=False,
                    reason="财报新增事实",
                )
            ],
            usage_input_tokens=10,
            usage_output_tokens=20,
        ),
    )
    # A new development cannot silently change a screened event's evidence.
    await add_raw(analysis, NORMAL.replace("20%", "25%"), 2)
    await store.scan()
    events = await store.events()
    assert events["total"] == 2
    second = await store.reserve(False)
    assert second and second["items"][0].event_id == first["items"][0].event_id
    await store.finish(second["call_id"], result=result_for(second["items"]))
    usage = await store.usage()
    assert usage["screening_tokens"] == 30
    assert usage["consumed_tokens"] == 76
    assert usage["screening_calls"] == usage["analysis_calls"] == 1


@pytest.mark.parametrize(
    "priority,urgent,expected",
    [
        ("low", False, "cancelled"),
        ("high", False, "pending"),
        ("low", True, "pending"),
    ],
)
async def test_screening_rejection_and_high_impact_override(analysis, priority, urgent, expected):
    from smell.analysis.schemas import ScreeningItem, ScreeningOutput

    store = analysis.store
    await enable(store, budget=200_000, screening_enabled=True)
    await add_raw(analysis, URGENT if urgent else NORMAL)
    await store.scan()
    await make_due(analysis)
    call = await store.reserve(urgent, screening=True)
    await store.finish(
        call["call_id"],
        result=ScreeningOutput(
            decisions=[
                ScreeningItem(
                    event_id=call["items"][0].event_id,
                    priority=priority,
                    escalate=False,
                    uncertain=True,
                    reason="待确认",
                )
            ],
            usage_input_tokens=10,
            usage_output_tokens=10,
        ),
    )
    event = await store.event(int(call["items"][0].event_id))
    assert event["status"] == expected
    assert event["screening"]["escalate"] == (expected == "pending")


async def test_screening_failure_is_retriable_and_charged_conservatively(analysis):
    store = analysis.store
    await enable(store, budget=200_000, screening_enabled=True)
    await add_raw(analysis, NORMAL)
    await store.scan()
    await make_due(analysis)
    call = await store.reserve(False, screening=True)
    await store.finish(call["call_id"], error="初筛连接失败")
    event_id = int(call["items"][0].event_id)
    event = await store.event(event_id)
    assert event["status"] == "failed" and event["screening"] is None
    assert (await store.usage())["estimated_tokens"] > 0
    await store.retry(event_id)
    assert await store.reserve(False) is None
    assert await store.reserve(False, screening=True) is not None


async def test_pipeline_worker_uses_separate_models(analysis, monkeypatch):
    from smell.analysis.schemas import ScreeningItem, ScreeningOutput
    from smell.analysis.worker import execute_pipeline_lane

    store = analysis.store
    await enable(
        store,
        budget=200_000,
        screening_enabled=True,
        screening_profile_id="small",
        normal_profile_id="large",
    )
    await add_raw(analysis, NORMAL)
    await store.scan()
    await make_due(analysis)
    calls = []

    def resolve(profile_id):
        selected = configured_models().resolve(profile_id)
        selected.values.model_name = profile_id
        return selected

    async def screen(items, values, **kwargs):
        calls.append(values.model_name)
        return ScreeningOutput(
            decisions=[
                ScreeningItem(
                    event_id=item.event_id,
                    priority="medium",
                    escalate=True,
                    uncertain=False,
                    reason="有新增事实",
                )
                for item in items
            ],
            usage_input_tokens=10,
            usage_output_tokens=10,
        )

    async def analyze(items, values, **kwargs):
        calls.append(values.model_name)
        return result_for(items)

    monkeypatch.setattr("smell.analysis.worker.screen_batch", screen)
    monkeypatch.setattr("smell.analysis.worker.analyze_batch", analyze)
    await execute_pipeline_lane(store, SimpleNamespace(resolve=resolve), False)
    assert calls == ["small", "large"]
    assert (await store.events())["items"][0]["status"] == "completed"


@pytest.mark.parametrize("importance,expected", [(69, 0), (70, 1)])
async def test_notification_uses_analysis_importance_not_rule_lane(analysis, importance, expected):
    store = analysis.store
    await enable(store, budget=200_000)
    await add_raw(analysis, NORMAL)
    await store.scan()
    await make_due(analysis)
    call = await store.reserve(False)
    result = result_for(call["items"])
    result.results[0].result.importance = importance
    await store.finish(call["call_id"], result=result)
    assert len((await store.notifications())["items"]) == expected


async def test_screening_respects_budget_and_manual_override(analysis, monkeypatch):
    from smell.analysis.schemas import ScreeningItem, ScreeningOutput

    store = analysis.store
    await enable(store, budget=1000, screening_enabled=True)
    await add_raw(analysis, NORMAL)
    await store.scan()
    await make_due(analysis)
    assert await store.reserve(False, screening=True) is None
    assert (await store.events())["items"][0]["status"] == "budget_wait"
    await enable(store, budget=200_000, screening_enabled=True)
    call = await store.reserve(False, screening=True)
    await store.finish(
        call["call_id"],
        result=ScreeningOutput(
            decisions=[
                ScreeningItem(
                    event_id=call["items"][0].event_id,
                    priority="low",
                    escalate=False,
                    uncertain=False,
                    reason="没有新增事实",
                )
            ],
            usage_input_tokens=10,
            usage_output_tokens=10,
        ),
    )
    event_id = int(call["items"][0].event_id)
    await store.retry(event_id)
    event = await store.event(event_id)
    assert event["screening"]["manual_override"] is True
    assert await store.reserve(False) is not None
