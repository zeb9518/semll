"""Only isolated test streams are mutated; never inspect/delete production queue entries."""

import os
from datetime import UTC, date, datetime, timedelta

import pytest
from test_ingestion import ingestion as ingestion_fixture

from smell.queue_retention import QueueRetention
from smell.retention import CleanupFilter

pytestmark = pytest.mark.skipif(
    os.environ.get("SMELL_RUN_INTEGRATION") != "1", reason="Isolated Redis integration tests"
)
ingestion = ingestion_fixture
NOW = datetime(2026, 12, 9, tzinfo=UTC)


def entry_id(days, seq=0):
    return f"{int((NOW - timedelta(days=days)).timestamp() * 1000)}-{seq}"


async def test_all_groups_ack_pending_undelivered_recent_and_dead_letters(ingestion):
    r, stream, group = ingestion.redis, ingestion.stream, ingestion.group
    store = QueueRetention(r, stream, group)
    await r.xgroup_create(stream, "second", "0")
    ids = [entry_id(30, n) for n in range(4)] + [entry_id(1)]
    for id_ in ids:
        await r.xadd(stream, {"message": "test"}, id=id_)
    await r.xreadgroup(group, "a", {stream: ">"}, count=3)
    await r.xack(stream, group, ids[0], ids[1])
    await r.xreadgroup("second", "b", {stream: ">"}, count=2)
    await r.xack(stream, "second", ids[0])
    await r.xadd(f"{stream}:dead", {"message": "bad"})
    preview = await store.scan(CleanupFilter(), 15, now=NOW)
    assert preview["count"] == 1
    assert await r.xlen(stream) == 5
    pending_before = await r.xpending(stream, group)
    result = await store.scan(CleanupFilter(), 15, now=NOW, delete=True)
    assert result["count"] == 1
    assert [id_ for id_, _ in await r.xrange(stream)] == ids[1:]
    assert await r.xpending(stream, group) == pending_before
    assert await r.xlen(f"{stream}:dead") == 1
    assert (await store.scan(CleanupFilter(), 15, now=NOW, delete=True))["count"] == 0
    storage = await store.storage()
    assert storage["entries"] == 4
    assert storage["stream_bytes"] > 0
    assert storage["dead_letter_entries"] == 1
    await r.delete(store.result_key)


async def test_group_reset_after_preview_and_missing_group_fail_closed(ingestion):
    r, stream, group = ingestion.redis, ingestion.stream, ingestion.group
    store = QueueRetention(r, stream, group)
    id_ = await r.xadd(stream, {"message": "test"}, id=entry_id(30))
    await r.xreadgroup(group, "a", {stream: ">"})
    await r.xack(stream, group, id_)
    assert (await store.scan(CleanupFilter(), 7, now=NOW))["count"] == 1
    await r.xgroup_setid(stream, group, "0")
    assert (await store.scan(CleanupFilter(), 7, now=NOW, delete=True))["count"] == 0
    await r.xgroup_destroy(stream, group)
    assert (await store.scan(CleanupFilter(), 7, now=NOW, delete=True))["count"] == 0
    assert await r.xlen(stream) == 1
    await r.delete(store.result_key)


async def test_date_range_boundaries_and_multiple_batches(ingestion):
    r, stream, group = ingestion.redis, ingestion.stream, ingestion.group
    store = QueueRetention(r, stream, group)
    start_ms = int(datetime(2026, 10, 31, 16, tzinfo=UTC).timestamp() * 1000)
    end_ms = start_ms + 86_400_000
    ids = [f"{start_ms - 1}-0"] + [f"{start_ms}-{n}" for n in range(405)]
    ids += [f"{end_ms - 1}-0", f"{end_ms}-0"]
    for id_ in ids:
        await r.xadd(stream, {"message": "test"}, id=id_)
    await r.xreadgroup(group, "a", {stream: ">"})
    await r.xack(stream, group, *ids)
    filters = CleanupFilter(start_date=date(2026, 11, 1), end_date=date(2026, 11, 1))
    preview = await store.scan(filters, 15, now=NOW)
    assert preview["count"] == 406
    result = await store.scan(filters, 15, now=NOW, delete=True)
    assert result["count"] == preview["count"]
    assert [id_ for id_, _ in await r.xrange(stream)] == [ids[0], ids[-1]]
    await r.delete(store.result_key)


async def test_new_group_after_preview_preserves_unread_messages(ingestion):
    r, stream, group = ingestion.redis, ingestion.stream, ingestion.group
    store = QueueRetention(r, stream, group)
    id_ = await r.xadd(stream, {"message": "test"}, id=entry_id(20))
    await r.xreadgroup(group, "a", {stream: ">"})
    await r.xack(stream, group, id_)
    assert (await store.scan(CleanupFilter(), 15, now=NOW))["count"] == 1
    await r.xgroup_create(stream, "new-consumer", "0")
    assert (await store.scan(CleanupFilter(), 15, now=NOW, delete=True))["count"] == 0
    assert await r.xlen(stream) == 1
    await r.delete(store.result_key)


async def test_acknowledged_recent_and_exact_cutoff_are_retained(ingestion):
    r, stream, group = ingestion.redis, ingestion.stream, ingestion.group
    store = QueueRetention(r, stream, group)
    ids = [entry_id(16), entry_id(15), entry_id(1)]
    for id_ in ids:
        await r.xadd(stream, {"message": "test"}, id=id_)
    await r.xreadgroup(group, "a", {stream: ">"})
    await r.xack(stream, group, *ids)
    assert (await store.scan(CleanupFilter(), 15, now=NOW, delete=True))["count"] == 1
    assert [id_ for id_, _ in await r.xrange(stream)] == ids[1:]
    await r.delete(store.result_key)
