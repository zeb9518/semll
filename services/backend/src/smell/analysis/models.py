from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class AnalysisBase(DeclarativeBase):
    """Separate additive schema: analysis never changes the original message tables."""


class AnalysisPreferences(AnalysisBase):
    __tablename__ = "ai_analysis_preferences"
    __table_args__ = (CheckConstraint("id = 1"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    daily_token_budget: Mapped[int] = mapped_column(Integer, default=30_000)
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    normal_profile_id: Mapped[str | None] = mapped_column(String(100))
    urgent_profile_id: Mapped[str | None] = mapped_column(String(100))
    screening_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    screening_profile_id: Mapped[str | None] = mapped_column(String(100))
    watermark: Mapped[int] = mapped_column(BigInteger, default=0)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stats_day: Mapped[date | None] = mapped_column(Date)
    skipped_messages: Mapped[int] = mapped_column(Integer, default=0)


class AnalysisEvent(AnalysisBase):
    __tablename__ = "ai_analysis_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    representative_raw_id: Mapped[int] = mapped_column(BigInteger)
    dedup_key: Mapped[str] = mapped_column(String(64), index=True)
    urgency: Mapped[str] = mapped_column(String(20), index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    reason: Mapped[str] = mapped_column(String(300))
    screening: Mapped[dict | None] = mapped_column(JSONB)
    result: Mapped[dict | None] = mapped_column(JSONB)
    input_truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(String(300))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AnalysisMessageLink(AnalysisBase):
    __tablename__ = "ai_analysis_message_links"

    raw_message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("ai_analysis_events.id"), index=True
    )
    is_duplicate: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AnalysisUsageCall(AnalysisBase):
    __tablename__ = "ai_analysis_usage_calls"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    budget_day: Mapped[date] = mapped_column(Date, index=True)
    urgency: Mapped[str] = mapped_column(String(20))
    profile_id: Mapped[str] = mapped_column(String(100), default="legacy", index=True)
    credential_version: Mapped[str] = mapped_column(String(100), default="legacy", index=True)
    model_name: Mapped[str] = mapped_column(String(200), default="")
    stage: Mapped[str] = mapped_column(String(20), default="analysis", server_default="analysis")
    event_ids: Mapped[list[int]] = mapped_column(JSONB)
    reserved_tokens: Mapped[int] = mapped_column(Integer)
    charged_tokens: Mapped[int | None] = mapped_column(Integer)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    estimated: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="reserved")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AnalysisNotification(AnalysisBase):
    __tablename__ = "ai_analysis_notifications"
    __table_args__ = (UniqueConstraint("event_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("ai_analysis_events.id"))
    title: Mapped[str] = mapped_column(String(300))
    message: Mapped[str] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
