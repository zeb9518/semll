from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert, select
from test_analysis_persistence import add_raw, analysis, ingestion  # noqa: F401

from smell.analysis.models import AnalysisEvent, AnalysisMessageLink, AnalysisNotification
from smell.analysis.store import utcnow
from smell.db import RawMessage
from smell.retention import CleanupFilter, RetentionSettings, RetentionStore, router

HEADERS = {"X-Smell-Request": "1", "Origin": "http://localhost:3000"}


def test_api_validation_and_mutation_protection():
    app = FastAPI()
    app.include_router(router)
    app.state.telegram = SimpleNamespace(
        settings=SimpleNamespace(cors_origins=["http://localhost:3000"])
    )
    app.state.retention = SimpleNamespace(save=AsyncMock(return_value={}), cleanup=AsyncMock())
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        for days in (0, 1, 8, 30, True, "7"):
            assert (
                client.post(
                    "/api/v1/settings/retention", headers=HEADERS, json={"retention_days": days}
                ).status_code
                == 422
            )
        for days in (7, 15):
            assert (
                client.post(
                    "/api/v1/settings/retention", headers=HEADERS, json={"retention_days": days}
                ).status_code
                == 200
            )
        assert client.post("/api/v1/settings/retention/cleanup").status_code == 403
        app.state.retention.cleanup.assert_not_awaited()


@pytest.mark.skipif(
    __import__("os").environ.get("SMELL_RUN_INTEGRATION") != "1",
    reason="Isolated PostgreSQL integration test",
)
@pytest.mark.parametrize("days", [7, 15])
async def test_retention_boundaries_protection_and_schedule(analysis, days):  # noqa: F811
    now = utcnow()
    store = RetentionStore(analysis.engine)
    assert (await store.preferences())["auto_cleanup"] is False
    assert await store.cleanup(scheduled=True, now=now) is None
    await store.save(RetentionSettings(retention_days=days, auto_cleanup=True))
    ids = []
    async with analysis.sessions.begin() as session:
        for number, age in enumerate([days + 1, days, days - 1, days + 2, days + 3]):
            instant = now - timedelta(days=age)
            ids.append(
                await session.scalar(
                    insert(RawMessage)
                    .values(
                        chat_id=1,
                        message_id=number,
                        revision="original",
                        text="test",
                        source="test",
                        published_at=instant,
                        received_at=instant,
                    )
                    .returning(RawMessage.id)
                )
            )
        for raw_id, status in [(ids[0], "completed"), (ids[3], "processing")]:
            event_id = await session.scalar(
                insert(AnalysisEvent)
                .values(
                    representative_raw_id=raw_id,
                    dedup_key=str(raw_id),
                    urgency="normal",
                    status=status,
                    reason="test",
                    created_at=now - timedelta(days=days + 1),
                    due_at=now,
                )
                .returning(AnalysisEvent.id)
            )
            await session.execute(
                insert(AnalysisMessageLink).values(raw_message_id=raw_id, event_id=event_id)
            )
        # Recently received old messages are also protected.
        from sqlalchemy import update

        await session.execute(
            update(RawMessage).where(RawMessage.id == ids[4]).values(received_at=now)
        )
    preview = await store.preview(CleanupFilter(), now=now)
    result = await store.cleanup(scheduled=True, now=now)
    assert preview["counts"] == result["last_result"]
    assert result["last_result"] == {
        "messages": 1,
        "analyses": 1,
        "usage_calls": 0,
        "notifications": 0,
    }
    async with analysis.sessions() as session:
        remaining = set((await session.scalars(select(RawMessage.id))).all())
    assert remaining == set(ids[1:])
    assert await store.cleanup(scheduled=True, now=now + timedelta(hours=23)) is None
    assert (await store.cleanup(now=now))["last_result"]["messages"] == 0
    assert await store.cleanup(scheduled=True, now=now + timedelta(days=1)) is not None


@pytest.mark.parametrize(
    "body",
    [
        {"start_date": "2026-11-01"},
        {"end_date": "2026-11-02"},
        {"start_date": "2026-11-03", "end_date": "2026-11-02"},
        {"start_date": "bad", "end_date": "2026-11-02"},
    ],
)
def test_invalid_date_ranges(body):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        CleanupFilter(**body)


@pytest.mark.skipif(
    __import__("os").environ.get("SMELL_RUN_INTEGRATION") != "1",
    reason="Isolated PostgreSQL integration test",
)
async def test_date_preview_matches_cleanup_and_protects_other_analyses(analysis):  # noqa: F811
    now = datetime(2026, 12, 9, tzinfo=UTC)
    store = RetentionStore(analysis.engine)
    filters = CleanupFilter(start_date=date(2026, 11, 1), end_date=date(2026, 11, 1))
    instants = [
        datetime(2026, 10, 31, 15, 59, 59, tzinfo=UTC),
        datetime(2026, 10, 31, 16, tzinfo=UTC),
        datetime(2026, 11, 1, 15, 59, 59, tzinfo=UTC),
        datetime(2026, 11, 1, 16, tzinfo=UTC),
        datetime(2026, 11, 1, 10, tzinfo=UTC),
    ]
    ids = []
    async with analysis.sessions.begin() as session:
        for number, instant in enumerate(instants):
            ids.append(
                await session.scalar(
                    insert(RawMessage)
                    .values(
                        chat_id=1,
                        message_id=number,
                        revision="original",
                        text="test",
                        source="test",
                        published_at=instant,
                        received_at=instant,
                    )
                    .returning(RawMessage.id)
                )
            )
        for raw_id, instant in [(ids[1], instants[1]), (ids[4], instants[3])]:
            event_id = await session.scalar(
                insert(AnalysisEvent)
                .values(
                    representative_raw_id=raw_id,
                    dedup_key=str(raw_id),
                    urgency="normal",
                    status="completed",
                    reason="test",
                    created_at=instant,
                    due_at=instant,
                )
                .returning(AnalysisEvent.id)
            )
            await session.execute(
                insert(AnalysisMessageLink).values(raw_message_id=raw_id, event_id=event_id)
            )
            await session.execute(
                insert(AnalysisNotification).values(event_id=event_id, title="test", message="test")
            )
    preview = await store.preview(filters, now=now)
    assert preview["counts"] == {"messages": 2, "analyses": 1, "notifications": 1, "usage_calls": 0}
    async with analysis.sessions() as session:
        assert len((await session.scalars(select(RawMessage.id))).all()) == 5
    storage = await store.storage()
    assert storage["counts"] == {"messages": 5, "analyses": 2}
    assert storage["history_bytes"] > 0
    assert storage["database_bytes"] >= storage["history_bytes"]
    result = await store.cleanup(filters=filters, now=now)
    assert result["last_result"] == preview["counts"]
    async with analysis.sessions() as session:
        assert set((await session.scalars(select(RawMessage.id))).all()) == {ids[0], ids[3], ids[4]}
    assert (await store.preview(filters, now=now))["counts"]["messages"] == 0
