"""Durable queue and atomic token reservations. Original messages remain read-only."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import distinct, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from smell.ad_filter import classify_message
from smell.analysis.models import (
    AnalysisEvent,
    AnalysisMessageLink,
    AnalysisNotification,
    AnalysisPreferences,
    AnalysisUsageCall,
)
from smell.analysis.rules import canonical_text, classify_candidate, event_topic
from smell.analysis.schemas import AnalysisInput
from smell.analysis.workflow import estimate_input_tokens, output_token_limit
from smell.db import MessageAdClassification, RawMessage
from smell.repository import RepositoryUnavailable

TIMEZONE = ZoneInfo("Asia/Shanghai")
PREFERENCES_LOCK = 1_973_613_101
WORKER_LOCK = 1_973_613_102
BACKFILL_PREFIX = "手动历史补分析 · "
DEFAULTS = {
    "enabled": False,
    "daily_token_budget": 30_000,
    "notifications_enabled": True,
    "normal_profile_id": None,
    "urgent_profile_id": None,
    "screening_enabled": False,
    "screening_profile_id": None,
}


def utcnow() -> datetime:
    return datetime.now(UTC)


def selected_profile_id(normal_id: str | None, urgent_id: str | None, urgent: bool) -> str | None:
    return (urgent_id or normal_id) if urgent else normal_id


def budget_day(now: datetime | None = None):
    return (now or utcnow()).astimezone(TIMEZONE).date()


def day_bounds(now: datetime):
    start = datetime.combine(budget_day(now), datetime.min.time(), TIMEZONE)
    return start, start + timedelta(days=1)


class AnalysisStore:
    def __init__(self, engine: AsyncEngine | None):
        self.engine = engine
        self.sessions = async_sessionmaker(engine, expire_on_commit=False) if engine else None

    def _sessions(self):
        if self.sessions is None:
            raise RepositoryUnavailable("请先配置 PostgreSQL 并初始化分析数据表。")
        return self.sessions

    async def _locked_preferences(self, session) -> AnalysisPreferences:
        # A database transaction lock covers creation as well as both scheduler lanes.
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PREFERENCES_LOCK})
        await session.execute(insert(AnalysisPreferences).values(id=1).on_conflict_do_nothing())
        return await session.scalar(
            select(AnalysisPreferences).where(AnalysisPreferences.id == 1).with_for_update()
        )

    @staticmethod
    def _preferences(row) -> dict:
        return {
            **({name: getattr(row, name) for name in DEFAULTS} if row else DEFAULTS),
            "timezone": "Asia/Shanghai",
            "urgent_reserve_percent": 20,
            "normal_interval_seconds": 600,
            "low_interval_seconds": 3600,
            "batch_size": 5,
        }

    async def preferences(self) -> dict:
        async with self._sessions()() as session:
            return self._preferences(await session.get(AnalysisPreferences, 1))

    async def save_preferences(self, **values) -> dict:
        now = utcnow()
        async with self._sessions().begin() as session:
            row = await self._locked_preferences(session)
            if row.enabled != values["enabled"]:
                # Starting/restarting never backfills messages received while disabled.
                row.watermark = await session.scalar(select(func.max(RawMessage.id))) or 0
                row.activated_at = now if values["enabled"] else None
                await session.execute(
                    update(AnalysisEvent)
                    .where(AnalysisEvent.status.in_(["pending", "budget_wait"]))
                    .values(status="cancelled", error="分析开关已变更，未发起的任务已取消。")
                )
            if values["daily_token_budget"] > row.daily_token_budget:
                await session.execute(
                    update(AnalysisEvent)
                    .where(AnalysisEvent.status == "budget_wait")
                    .values(due_at=now)
                )
            for key, value in values.items():
                setattr(row, key, value)
            return self._preferences(row)

    async def heartbeat(self):
        async with self._sessions().begin() as session:
            row = await self._locked_preferences(session)
            row.worker_last_seen_at = utcnow()

    async def expire_stale(self):
        async with self._sessions().begin() as session:
            await self._locked_preferences(session)
            await session.execute(
                update(AnalysisEvent)
                .where(
                    AnalysisEvent.status.in_(["pending", "budget_wait"]),
                    AnalysisEvent.created_at < utcnow() - timedelta(hours=24),
                )
                .values(status="cancelled", error="线索已超过 24 小时，已取消过期分析。")
            )

    async def note_model_unavailable(self):
        async with self._sessions().begin() as session:
            prefs = await self._locked_preferences(session)
            if not prefs.enabled:
                return
            events = list(
                await session.scalars(
                    select(AnalysisEvent)
                    .outerjoin(
                        AnalysisNotification, AnalysisNotification.event_id == AnalysisEvent.id
                    )
                    .where(
                        AnalysisEvent.urgency == "urgent",
                        AnalysisEvent.status == "pending",
                        AnalysisEvent.created_at >= utcnow() - timedelta(hours=2),
                        AnalysisNotification.id.is_(None),
                    )
                    .order_by(AnalysisEvent.id)
                    .limit(100)
                )
            )
            for event in events:
                await self._notify(
                    session,
                    event,
                    "紧急线索暂未分析：请完成 AI 配置并允许模型分析。原始信息尚未核验。",
                )

    async def status(self, model_ready: bool) -> dict:
        async with self._sessions()() as session:
            row = await session.get(AnalysisPreferences, 1)
            counts = dict(
                (
                    await session.execute(
                        select(AnalysisEvent.status, func.count()).group_by(AnalysisEvent.status)
                    )
                ).all()
            )
            recent_calls = list(
                await session.scalars(
                    select(AnalysisUsageCall)
                    .where(AnalysisUsageCall.created_at > utcnow() - timedelta(minutes=15))
                    .order_by(AnalysisUsageCall.id.desc())
                    .limit(30)
                )
            )
        histories = {}
        for call in recent_calls:
            key = (call.profile_id, call.credential_version)
            history = histories.setdefault(key, [])
            if len(history) < 3:
                history.append(call)
        cooling_down = any(
            len(history) == 3 and all(call.status == "failed" for call in history)
            for history in histories.values()
        )
        seen = row.worker_last_seen_at if row else None
        running = bool(seen and utcnow() - seen < timedelta(seconds=20))
        enabled = bool(row and row.enabled)
        return {
            "enabled": enabled,
            "model_ready": model_ready,
            "worker_state": "running" if running else "offline",
            "worker_last_seen_at": seen.isoformat() if seen else None,
            "queue": {
                name: counts.get(name, 0)
                for name in ("pending", "processing", "budget_wait", "failed")
            },
            "message": (
                "模型连续失败，已暂停新请求以保护预算；15 分钟冷却后再尝试。"
                if cooling_down
                else None
            )
            if enabled and running and model_ready
            else (
                "自动分析尚未开启。"
                if not enabled
                else "请先完成 AI 配置并允许模型分析。"
                if not model_ready
                else "分析进程尚未运行。"
            ),
        }

    async def _notify(self, session, event, message: str):
        if event.status == "completed":
            if not event.result or event.result.get("importance", 0) < 70:
                existing_notice = await session.scalar(
                    select(AnalysisNotification.id).where(AnalysisNotification.event_id == event.id)
                )
                if existing_notice is None:
                    return
            if event.reason.startswith(BACKFILL_PREFIX):
                return
        elif event.urgency != "urgent":
            return
        preferences = await session.get(AnalysisPreferences, 1)
        if not preferences or not preferences.notifications_enabled:
            return
        # One durable notice per event, including failures; duplicates cannot alert again.
        statement = insert(AnalysisNotification).values(
            event_id=event.id, title="重要事件 · 尚未核验", message=message[:1000]
        )
        if event.status == "completed":
            # Upgrade a prior failure notice in place, without a second alert or unread reset.
            statement = statement.on_conflict_do_update(
                index_elements=[AnalysisNotification.event_id],
                set_={"title": statement.excluded.title, "message": statement.excluded.message},
            )
        else:
            statement = statement.on_conflict_do_nothing(
                index_elements=[AnalysisNotification.event_id]
            )
        await session.execute(statement)

    async def _related_event(self, session, raw, candidate, now):
        topic = event_topic(raw.text)
        if topic is None:
            return None
        rows = (
            await session.execute(
                select(AnalysisEvent, RawMessage)
                .join(RawMessage, RawMessage.id == AnalysisEvent.representative_raw_id)
                .where(
                    AnalysisEvent.status.in_(["pending", "budget_wait"]),
                    AnalysisEvent.created_at >= now - timedelta(minutes=10),
                    AnalysisEvent.urgency == candidate.urgency,
                    AnalysisEvent.screening.is_(None),
                )
                .order_by(AnalysisEvent.id.desc())
                .limit(100)
            )
        ).all()
        for event, representative in rows:
            if abs((raw.published_at - representative.published_at).total_seconds()) > 600:
                continue
            if event_topic(representative.text) != topic:
                continue
            count = await session.scalar(
                select(func.count())
                .select_from(AnalysisMessageLink)
                .where(
                    AnalysisMessageLink.event_id == event.id,
                    AnalysisMessageLink.is_duplicate.is_(False),
                )
            )
            if count < 8:
                return event
        return None

    async def _event_input(self, session, event, raw):
        # Duplicates don't inflate the prompt. Related developments retain their timestamps.
        sources = list(
            await session.scalars(
                select(RawMessage)
                .join(AnalysisMessageLink, AnalysisMessageLink.raw_message_id == RawMessage.id)
                .where(
                    AnalysisMessageLink.event_id == event.id,
                    AnalysisMessageLink.is_duplicate.is_(False),
                )
                .order_by(RawMessage.published_at, RawMessage.id)
                .limit(8)
            )
        )
        if len(sources) <= 1:
            return AnalysisInput(
                event_id=str(event.id),
                text=raw.text,
                source=raw.source,
                published_at=raw.published_at,
            )
        return AnalysisInput(
            event_id=str(event.id),
            source=raw.source,
            published_at=raw.published_at,
            is_grouped=True,
            input_truncated=any(len(item.text) > 500 for item in sources),
            text="\n\n".join(
                f"[报道 {index + 1} · 来源 {item.source} · {item.published_at.isoformat()}]\n"
                f"{item.text[:500]}"
                for index, item in enumerate(sources)
            ),
        )

    async def reconcile_usage(self):
        """Correct legacy estimated charges only when provider usage was recorded."""
        async with self._sessions().begin() as session:
            await self._locked_preferences(session)
            await session.execute(
                update(AnalysisUsageCall)
                .where(
                    AnalysisUsageCall.status != "reserved",
                    AnalysisUsageCall.estimated.is_(True),
                    AnalysisUsageCall.charged_tokens > 0,
                    AnalysisUsageCall.input_tokens.is_not(None),
                    AnalysisUsageCall.output_tokens.is_not(None),
                )
                .values(
                    charged_tokens=AnalysisUsageCall.input_tokens + AnalysisUsageCall.output_tokens,
                    estimated=False,
                )
            )

    async def reconcile_queue(self):
        """Re-screen unsent work after a rule upgrade; preserve originals and sent history."""
        now = utcnow()
        async with self._sessions().begin() as session:
            await self._locked_preferences(session)
            rows = (
                await session.execute(
                    select(AnalysisEvent, RawMessage)
                    .join(RawMessage, RawMessage.id == AnalysisEvent.representative_raw_id)
                    .where(AnalysisEvent.status.in_(["pending", "budget_wait"]))
                    .order_by(AnalysisEvent.id)
                    .limit(5000)
                )
            ).all()
            groups = {}
            for event, raw in rows:
                if event.screening is not None:
                    continue
                candidate = classify_candidate(raw.text, raw.source)
                if not candidate.relevant:
                    event.status, event.error = (
                        "cancelled",
                        "低价值或非事件消息，已由新版筛选跳过。",
                    )
                    continue
                event.urgency = (
                    "normal"
                    if event.reason.startswith(BACKFILL_PREFIX)
                    or raw.published_at < now - timedelta(hours=2)
                    else candidate.urgency
                )
                if not event.reason.startswith(BACKFILL_PREFIX):
                    event.reason = candidate.reason
                raw_topic = event_topic(raw.text)
                topic = (event.urgency, raw_topic) if raw_topic else None
                count = await session.scalar(
                    select(func.count())
                    .select_from(AnalysisMessageLink)
                    .where(
                        AnalysisMessageLink.event_id == event.id,
                        AnalysisMessageLink.is_duplicate.is_(False),
                    )
                )
                target = groups.get(topic) if topic else None
                if (
                    target
                    and abs((raw.published_at - target[1]).total_seconds()) <= 600
                    and target[2] + count <= 8
                ):
                    await session.execute(
                        update(AnalysisMessageLink)
                        .where(
                            AnalysisMessageLink.event_id == event.id,
                        )
                        .values(event_id=target[0].id)
                    )
                    event.status, event.error = "cancelled", "已合并至同主题事件。"
                    groups[topic] = (target[0], target[1], target[2] + count)
                elif topic:
                    count = await session.scalar(
                        select(func.count())
                        .select_from(AnalysisMessageLink)
                        .where(
                            AnalysisMessageLink.event_id == event.id,
                            AnalysisMessageLink.is_duplicate.is_(False),
                        )
                    )
                    groups[topic] = (event, raw.published_at, count)
                if event.status != "cancelled":
                    event.due_at = min(
                        event.due_at,
                        now + timedelta(seconds=60 if event.urgency == "urgent" else 600),
                    )

    async def scan(self, limit: int = 100) -> int:
        now = utcnow()
        async with self._sessions().begin() as session:
            prefs = await self._locked_preferences(session)
            if not prefs.enabled:
                return 0
            if prefs.stats_day != budget_day(now):
                prefs.stats_day, prefs.skipped_messages = budget_day(now), 0
            rows = (
                await session.execute(
                    select(RawMessage, MessageAdClassification.is_ad, AnalysisMessageLink.event_id)
                    .outerjoin(
                        MessageAdClassification,
                        MessageAdClassification.raw_message_id == RawMessage.id,
                    )
                    .outerjoin(
                        AnalysisMessageLink, AnalysisMessageLink.raw_message_id == RawMessage.id
                    )
                    .where(RawMessage.id > prefs.watermark)
                    .order_by(RawMessage.id)
                    .limit(limit)
                )
            ).all()
            for raw, is_ad, linked_event_id in rows:
                prefs.watermark = raw.id
                if linked_event_id is not None:
                    continue
                # Read-only original access; schema/backfill/collector ownership stays separate.
                if is_ad is True or (is_ad is None and classify_message(raw.text).is_ad):
                    prefs.skipped_messages += 1
                    continue
                candidate = classify_candidate(raw.text, raw.source)
                if not candidate.relevant or raw.published_at < now - timedelta(hours=24):
                    prefs.skipped_messages += 1
                    continue
                existing = await session.scalar(
                    select(AnalysisEvent)
                    .join(RawMessage, RawMessage.id == AnalysisEvent.representative_raw_id)
                    .where(
                        AnalysisEvent.created_at >= now - timedelta(hours=24),
                        AnalysisEvent.dedup_key == candidate.dedup_key,
                        RawMessage.published_at >= now - timedelta(hours=24),
                    )
                    .order_by(AnalysisEvent.id.desc())
                    .limit(1)
                )
                # Strict near-duplicate equivalence is encoded in the canonical SHA-256 key.
                duplicate = existing is not None
                if existing is None:
                    existing = await self._related_event(session, raw, candidate, now)
                    if existing is not None:
                        previous_texts = await session.scalars(
                            select(RawMessage.text)
                            .join(
                                AnalysisMessageLink,
                                AnalysisMessageLink.raw_message_id == RawMessage.id,
                            )
                            .where(AnalysisMessageLink.event_id == existing.id)
                        )
                        duplicate = any(
                            canonical_text(value) == canonical_text(raw.text)
                            for value in previous_texts
                        )
                if existing is None:
                    urgency = candidate.urgency
                    # Old urgent messages retain evidence, but are no longer immediate alerts.
                    if urgency == "urgent" and raw.published_at < now - timedelta(hours=2):
                        urgency = "normal"
                    delay = {"urgent": 60, "normal": 600, "low": 3600}[urgency]
                    existing = AnalysisEvent(
                        representative_raw_id=raw.id,
                        dedup_key=candidate.dedup_key,
                        urgency=urgency,
                        reason=candidate.reason[:300],
                        due_at=now + timedelta(seconds=delay),
                        status="pending",
                        created_at=now,
                    )
                    session.add(existing)
                    await session.flush()
                await session.execute(
                    insert(AnalysisMessageLink)
                    .values(
                        raw_message_id=raw.id,
                        event_id=existing.id,
                        is_duplicate=duplicate,
                        created_at=now,
                    )
                    .on_conflict_do_nothing()
                )
            return len(rows)

    async def backfill(self, hours: int | None = 168, cursor: int | None = None) -> dict:
        """Queue at most ten historical events; never call a model or change raw/watermark."""
        now = utcnow()
        counts = {"scanned": 0, "queued": 0, "duplicates": 0, "already_linked": 0, "filtered": 0}
        async with self._sessions().begin() as session:
            prefs = await self._locked_preferences(session)
            if not prefs.enabled:
                raise ValueError("请先开启自动分析，再手动分析已有消息。")
            # Leave newly arriving, unscanned rows to automatic urgency routing.
            conditions = [RawMessage.id <= prefs.watermark]
            if hours is not None:
                conditions.append(RawMessage.published_at >= now - timedelta(hours=hours))
            if cursor is not None:
                conditions.append(RawMessage.id < cursor)
            rows = (
                await session.execute(
                    select(RawMessage, MessageAdClassification.is_ad, AnalysisMessageLink.event_id)
                    .outerjoin(
                        MessageAdClassification,
                        MessageAdClassification.raw_message_id == RawMessage.id,
                    )
                    .outerjoin(
                        AnalysisMessageLink, AnalysisMessageLink.raw_message_id == RawMessage.id
                    )
                    .where(*conditions)
                    .order_by(RawMessage.id.desc())
                    .limit(101)
                )
            ).all()
            last_id = None
            for raw, is_ad, linked_event_id in rows[:100]:
                counts["scanned"] += 1
                last_id = raw.id
                if linked_event_id is not None:
                    counts["already_linked"] += 1
                    continue
                if is_ad is True or (is_ad is None and classify_message(raw.text).is_ad):
                    counts["filtered"] += 1
                    continue
                candidate = classify_candidate(raw.text, raw.source)
                if not candidate.relevant:
                    counts["filtered"] += 1
                    continue
                existing = await session.scalar(
                    select(AnalysisEvent)
                    .where(AnalysisEvent.dedup_key == candidate.dedup_key)
                    .order_by(AnalysisEvent.id.desc())
                    .limit(1)
                )
                duplicate = existing is not None
                if existing is None:
                    existing = AnalysisEvent(
                        representative_raw_id=raw.id,
                        dedup_key=candidate.dedup_key,
                        urgency="normal",
                        reason=(BACKFILL_PREFIX + candidate.reason)[:300],
                        status="pending",
                        due_at=now,
                        created_at=now,
                    )
                    session.add(existing)
                    await session.flush()
                    counts["queued"] += 1
                else:
                    counts["duplicates"] += 1
                await session.execute(
                    insert(AnalysisMessageLink)
                    .values(
                        raw_message_id=raw.id,
                        event_id=existing.id,
                        is_duplicate=duplicate,
                        created_at=now,
                    )
                    .on_conflict_do_nothing()
                )
                if counts["queued"] == 10:
                    break
            has_more = len(rows) > counts["scanned"]
            return {
                **counts,
                "has_more": has_more,
                "next_cursor": str(last_id) if has_more and last_id is not None else None,
            }

    async def recover_interrupted(self) -> int:
        async with self._sessions().begin() as session:
            await self._locked_preferences(session)
            calls = list(
                await session.scalars(
                    select(AnalysisUsageCall)
                    .where(AnalysisUsageCall.status == "reserved")
                    .with_for_update()
                )
            )
            for call in calls:
                call.status, call.charged_tokens = "failed", call.reserved_tokens
                call.completed_at, call.estimated = utcnow(), True
                events = list(
                    await session.scalars(
                        select(AnalysisEvent).where(
                            AnalysisEvent.id.in_(call.event_ids),
                            AnalysisEvent.status == "processing",
                        )
                    )
                )
                for event in events:
                    event.status = "failed"
                    event.error = "分析进程中断；本次额度已保守记账，需手动重试。"
                    await self._notify(
                        session, event, "紧急线索暂未分析：进程中断。原始信息尚未核验。"
                    )
            return len(calls)

    async def reserve(
        self,
        urgent: bool,
        *,
        profile_id: str | None = None,
        credential_version: str = "legacy",
        model_name: str = "",
        selection_id: str | None = None,
        screening: bool = False,
    ) -> dict | None:
        now = utcnow()
        async with self._sessions().begin() as session:
            prefs = await self._locked_preferences(session)
            if not prefs.enabled:
                return None
            if screening and not prefs.screening_enabled:
                return None
            expected_selection = (
                prefs.screening_profile_id or prefs.normal_profile_id
                if screening
                else selected_profile_id(prefs.normal_profile_id, prefs.urgent_profile_id, urgent)
            )
            if profile_id is not None and selection_id != expected_selection:
                return None
            recent_calls = list(
                await session.scalars(
                    select(AnalysisUsageCall)
                    .where(
                        AnalysisUsageCall.profile_id == (profile_id or "legacy"),
                        AnalysisUsageCall.credential_version == credential_version,
                        AnalysisUsageCall.stage == ("screening" if screening else "analysis"),
                    )
                    .order_by(AnalysisUsageCall.id.desc())
                    .limit(3)
                )
            )
            if (
                len(recent_calls) == 3
                and all(call.status == "failed" for call in recent_calls)
                and recent_calls[0].created_at > now - timedelta(minutes=15)
            ):
                return None
            events = list(
                await session.scalars(
                    select(AnalysisEvent)
                    .where(
                        AnalysisEvent.status.in_(["pending", "budget_wait"]),
                        AnalysisEvent.due_at <= now,
                        (
                            AnalysisEvent.screening.is_(None)
                            if screening
                            else AnalysisEvent.screening.is_not(None)
                        )
                        if prefs.screening_enabled
                        else True,
                        AnalysisEvent.urgency == "urgent"
                        if urgent
                        else AnalysisEvent.urgency != "urgent",
                    )
                    .order_by(AnalysisEvent.due_at, AnalysisEvent.id)
                    .limit(1 if urgent else 5)
                    .with_for_update(skip_locked=True)
                )
            )
            if not events:
                return None
            current = []
            for event in events:
                raw = await session.get(RawMessage, event.representative_raw_id)
                is_backfill = event.reason.startswith(BACKFILL_PREFIX)
                if now - event.created_at > timedelta(hours=24) or (
                    not is_backfill and raw.published_at < now - timedelta(hours=24)
                ):
                    event.status, event.error = "cancelled", "线索已超过 24 小时，已取消过期分析。"
                    continue
                if urgent and raw.published_at < now - timedelta(hours=2):
                    event.urgency, event.due_at = "normal", now
                    continue
                candidate = classify_candidate(raw.text, raw.source)
                if not candidate.relevant:
                    event.status, event.error = "cancelled", "低价值或非事件消息，已跳过模型分析。"
                    continue
                current.append((event, await self._event_input(session, event, raw)))
            if not current:
                return None
            accounted = await session.scalar(
                select(
                    func.coalesce(
                        func.sum(
                            func.coalesce(
                                AnalysisUsageCall.charged_tokens, AnalysisUsageCall.reserved_tokens
                            )
                        ),
                        0,
                    )
                ).where(AnalysisUsageCall.budget_day == budget_day(now))
            )
            regular_accounted = await session.scalar(
                select(
                    func.coalesce(
                        func.sum(
                            func.coalesce(
                                AnalysisUsageCall.charged_tokens, AnalysisUsageCall.reserved_tokens
                            )
                        ),
                        0,
                    )
                ).where(
                    AnalysisUsageCall.budget_day == budget_day(now),
                    AnalysisUsageCall.urgency == "normal",
                )
            )
            available = prefs.daily_token_budget - accounted
            if not urgent:
                available = min(available, prefs.daily_token_budget * 80 // 100 - regular_accounted)
            # Shrink a normal batch when its conservative reservation cannot fit.
            while current:
                inputs = [item for _, item in current]
                max_output = (
                    min(2000, 400 * len(inputs)) if screening else output_token_limit(len(inputs))
                )
                reservation = estimate_input_tokens(inputs, screening=screening) + max_output
                if reservation <= available:
                    break
                if len(current) > 1:
                    current.pop()
                else:
                    event = current[0][0]
                    event.status, event.due_at = "budget_wait", day_bounds(now)[1]
                    event.error = "当日可用分析预算不足，等待下一预算日或调整预算。"
                    await self._notify(
                        session, event, "紧急线索暂未分析：当日预算不足。原始信息尚未核验。"
                    )
                    return None
            call = AnalysisUsageCall(
                budget_day=budget_day(now),
                urgency="urgent" if urgent else "normal",
                stage="screening" if screening else "analysis",
                event_ids=[event.id for event, _ in current],
                reserved_tokens=reservation,
                status="reserved",
                estimated=True,
                profile_id=profile_id or "legacy",
                credential_version=credential_version,
                model_name=model_name,
            )
            session.add(call)
            await session.flush()
            for event, _ in current:
                event.status, event.error = "processing", None
                event.attempts += 1
            return {"call_id": call.id, "items": inputs, "max_output_tokens": max_output}

    async def finish(self, call_id: int, result=None, error: str | None = None, *, not_sent=False):
        now = utcnow()
        async with self._sessions().begin() as session:
            await self._locked_preferences(session)
            call = await session.get(AnalysisUsageCall, call_id, with_for_update=True)
            if call is None or call.status != "reserved":
                return
            incoming = getattr(result, "usage_input_tokens", None)
            outgoing = getattr(result, "usage_output_tokens", None)
            known = (
                isinstance(incoming, int)
                and incoming >= 0
                and isinstance(outgoing, int)
                and outgoing >= 0
            )
            call.input_tokens, call.output_tokens = (incoming, outgoing) if known else (None, None)
            call.estimated = not known and not not_sent
            call.charged_tokens = (
                0 if not_sent else (call.reserved_tokens if call.estimated else incoming + outgoing)
            )
            call.status, call.completed_at = ("failed" if error else "completed"), now
            outputs = {item.event_id: item for item in getattr(result, "results", [])}
            skipped = set(getattr(result, "skipped_event_ids", []))
            decisions = {item.event_id: item for item in getattr(result, "decisions", [])}
            for event_id in call.event_ids:
                event = await session.get(AnalysisEvent, event_id)
                output = outputs.get(str(event_id))
                if not error and call.stage == "screening" and str(event_id) in decisions:
                    decision = decisions[str(event_id)]
                    # Preserve high-impact uncertainty and rule-detected emergencies.
                    escalate = (
                        decision.escalate
                        or decision.priority == "high"
                        or event.urgency == "urgent"
                    )
                    event.screening = {
                        **decision.model_dump(),
                        "escalate": escalate,
                        "profile_id": call.profile_id,
                        "model_name": call.model_name,
                    }
                    event.status = "pending" if escalate else "cancelled"
                    event.error = None if escalate else "初筛未升级：" + decision.reason
                    event.due_at = now
                    if decision.priority == "high" and not event.reason.startswith(BACKFILL_PREFIX):
                        raw = await session.get(RawMessage, event.representative_raw_id)
                        if raw.published_at >= now - timedelta(hours=2):
                            event.urgency = "urgent"
                    continue
                if not error and output:
                    event.result = output.result.model_dump(mode="json")
                    event.result["rule_version"] = output.rule_version
                    event.result["skill_version"] = output.skill_version
                    event.input_truncated = output.input_truncated
                    event.status, event.error, event.completed_at = "completed", None, now
                    await self._notify(
                        session,
                        event,
                        f"{output.result.title}。{output.result.summary} 原始信息尚未核验。",
                    )
                elif str(event_id) in skipped or not_sent:
                    event.status, event.error = (
                        "cancelled",
                        (
                            "任务在发起模型请求前已取消。"
                            if not_sent
                            else "模型筛选为低价值内容，未生成分析报告。"
                        ),
                    )
                    if not_sent:
                        await self._notify(
                            session,
                            event,
                            "紧急线索暂未分析：请求发起前配置已变更，未消耗额度。原始信息尚未核验。",
                        )
                else:
                    event.status = "failed"
                    event.error = error or "模型未返回该事件的完整结果，请手动重试。"
                    await self._notify(
                        session, event, "紧急线索暂未分析：模型请求未完成。原始信息尚未核验。"
                    )

    async def retry(self, event_id: int) -> dict | None:
        async with self._sessions().begin() as session:
            prefs = await self._locked_preferences(session)
            event = await session.get(AnalysisEvent, event_id, with_for_update=True)
            if event is None:
                return None
            if not prefs.enabled:
                raise ValueError("请先开启自动分析，再手动重试。")
            if event.status not in {"failed", "cancelled", "budget_wait"}:
                raise ValueError("此事件当前不能重试。")
            if utcnow() - event.created_at > timedelta(hours=24):
                raise ValueError("该事件已超过 24 小时，不再重试过期线索。")
            if event.screening and not event.screening.get("escalate"):
                event.screening = {
                    **event.screening,
                    "escalate": True,
                    "manual_override": True,
                }
            event.status, event.error, event.due_at = "pending", None, utcnow()
        return await self.event(event_id)

    async def _event_dict(self, session, event) -> dict:
        count, sources = (
            await session.execute(
                select(
                    func.count(AnalysisMessageLink.raw_message_id),
                    func.count(distinct(RawMessage.chat_id)),
                )
                .join(RawMessage, RawMessage.id == AnalysisMessageLink.raw_message_id)
                .where(AnalysisMessageLink.event_id == event.id)
            )
        ).one()
        result = event.result or {}
        published_at = await session.scalar(
            select(RawMessage.published_at).where(RawMessage.id == event.representative_raw_id)
        )
        return {
            "id": str(event.id),
            "status": event.status,
            "urgency": event.urgency,
            "title": result.get("title", "待分析财经线索"),
            "summary": result.get("summary", event.reason),
            "result": event.result,
            "screening": event.screening,
            "input_truncated": event.input_truncated,
            "is_backfill": event.reason.startswith(BACKFILL_PREFIX),
            "source_count": sources,
            "message_count": count,
            "created_at": event.created_at.isoformat(),
            "published_at": published_at.isoformat() if published_at else None,
            "completed_at": event.completed_at.isoformat() if event.completed_at else None,
            "error": event.error,
        }

    async def events(self, cursor=None, limit=20, status=None, urgency=None):
        conditions = []
        if status:
            conditions.append(AnalysisEvent.status == status)
        if urgency:
            conditions.append(AnalysisEvent.urgency == urgency)
        async with self._sessions()() as session:
            total = await session.scalar(
                select(func.count()).select_from(AnalysisEvent).where(*conditions)
            )
            if cursor:
                conditions.append(AnalysisEvent.id < cursor)
            rows = list(
                await session.scalars(
                    select(AnalysisEvent)
                    .where(*conditions)
                    .order_by(AnalysisEvent.id.desc())
                    .limit(limit + 1)
                )
            )
            return {
                "items": [await self._event_dict(session, event) for event in rows[:limit]],
                "total": total,
                "next_cursor": str(rows[limit - 1].id) if len(rows) > limit else None,
            }

    async def event(self, event_id):
        async with self._sessions()() as session:
            event = await session.get(AnalysisEvent, event_id)
            if event is None:
                return None
            result = await self._event_dict(session, event)
            raws = list(
                await session.scalars(
                    select(RawMessage)
                    .join(AnalysisMessageLink, AnalysisMessageLink.raw_message_id == RawMessage.id)
                    .where(AnalysisMessageLink.event_id == event_id)
                    .order_by(RawMessage.id)
                    .limit(51)
                )
            )
            result["sources"] = [
                {
                    "raw_message_id": str(raw.id),
                    "chat_id": str(raw.chat_id),
                    "message_id": str(raw.message_id),
                    "source": raw.source,
                    "published_at": raw.published_at.isoformat(),
                }
                for raw in raws[:50]
            ]
            result["sources_has_more"] = len(raws) > 50
            original = await session.get(RawMessage, event.representative_raw_id)
            result["raw_text"] = original.text[:20_000] if original else ""
            return result

    async def usage(self, profile_id: str | None = None, credential_version: str | None = None):
        now = utcnow()
        start, end = day_bounds(now)
        async with self._sessions()() as session:
            prefs = await session.get(AnalysisPreferences, 1)
            budget = prefs.daily_token_budget if prefs else DEFAULTS["daily_token_budget"]
            calls = list(
                await session.scalars(
                    select(AnalysisUsageCall).where(AnalysisUsageCall.budget_day == budget_day(now))
                )
            )
            duplicates = await session.scalar(
                select(func.count())
                .select_from(AnalysisMessageLink)
                .where(
                    AnalysisMessageLink.is_duplicate.is_(True),
                    AnalysisMessageLink.created_at >= start,
                    AnalysisMessageLink.created_at < end,
                )
            )
        global_consumed = sum(call.charged_tokens or 0 for call in calls)
        global_reserved = sum(call.reserved_tokens for call in calls if call.charged_tokens is None)
        regular_accounted = sum(
            call.charged_tokens if call.charged_tokens is not None else call.reserved_tokens
            for call in calls
            if call.urgency == "normal"
        )
        calls = [
            call
            for call in calls
            if (profile_id is None or call.profile_id == profile_id)
            and (credential_version is None or call.credential_version == credential_version)
        ]
        consumed = sum(call.charged_tokens or 0 for call in calls)
        reserved = sum(call.reserved_tokens for call in calls if call.charged_tokens is None)
        return {
            "day": budget_day(now).isoformat(),
            "timezone": "Asia/Shanghai",
            "budget_tokens": budget,
            "profile_id": profile_id,
            "credential_version": credential_version,
            "urgent_reserve_tokens": budget * 20 // 100,
            "consumed_tokens": consumed,
            "reserved_tokens": reserved,
            "global_consumed_tokens": global_consumed,
            "global_reserved_tokens": global_reserved,
            "total_accounted_tokens": global_consumed + global_reserved,
            "remaining_tokens": max(0, budget - global_consumed - global_reserved),
            "regular_remaining_tokens": max(
                0,
                min(
                    budget - global_consumed - global_reserved,
                    budget * 80 // 100 - regular_accounted,
                ),
            ),
            "screening_calls": sum(call.stage == "screening" for call in calls),
            "analysis_calls": sum(call.stage == "analysis" for call in calls),
            "screening_tokens": sum(
                call.charged_tokens or 0 for call in calls if call.stage == "screening"
            ),
            "calls_completed": sum(call.status == "completed" for call in calls),
            "calls_failed": sum(call.status == "failed" for call in calls),
            "input_tokens": sum(call.input_tokens or 0 for call in calls),
            "output_tokens": sum(call.output_tokens or 0 for call in calls),
            "estimated_tokens": sum(call.charged_tokens or 0 for call in calls if call.estimated),
            "duplicate_messages": duplicates,
            "skipped_messages": prefs.skipped_messages
            if prefs and prefs.stats_day == budget_day(now)
            else 0,
        }

    async def notifications(self, after_id=0, limit=50, unread_only=False):
        conditions = [AnalysisNotification.id > after_id]
        if unread_only:
            conditions.append(AnalysisNotification.read_at.is_(None))
        async with self._sessions()() as session:
            rows = list(
                await session.scalars(
                    select(AnalysisNotification)
                    .where(*conditions)
                    .order_by(AnalysisNotification.id)
                    .limit(limit + 1)
                )
            )
            unread = await session.scalar(
                select(func.count())
                .select_from(AnalysisNotification)
                .where(AnalysisNotification.read_at.is_(None))
            )
        return {
            "items": [
                {
                    "id": str(row.id),
                    "event_id": str(row.event_id),
                    "title": row.title,
                    "message": row.message,
                    "created_at": row.created_at.isoformat(),
                    "read_at": row.read_at.isoformat() if row.read_at else None,
                }
                for row in rows[:limit]
            ],
            "unread_count": unread,
            "next_cursor": str(rows[limit - 1].id) if len(rows) > limit else None,
        }

    async def read_notification(self, notification_id):
        async with self._sessions().begin() as session:
            row = await session.get(AnalysisNotification, notification_id, with_for_update=True)
            if row is None:
                return None
            row.read_at = row.read_at or utcnow()
            return {"id": str(row.id), "read_at": row.read_at.isoformat()}

    async def read_all_notifications(self):
        now = utcnow()
        async with self._sessions().begin() as session:
            result = await session.execute(
                update(AnalysisNotification)
                .where(
                    AnalysisNotification.read_at.is_(None), AnalysisNotification.created_at <= now
                )
                .values(read_at=now)
            )
            return {"updated": result.rowcount, "read_at": now.isoformat()}
