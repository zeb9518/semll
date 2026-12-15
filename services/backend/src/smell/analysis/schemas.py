"""Bounded structured output. Unknown attribution is preferable to invented symbols."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

Market = Literal["crypto", "us_stock", "market"]
Sentiment = Literal["bullish", "bearish", "neutral", "mixed", "uncertain"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AssetRef(StrictModel):
    market: Market
    symbol: str = Field(min_length=1, max_length=16)
    name: str = Field(min_length=1, max_length=80)


class Impact(StrictModel):
    market: Market
    symbol: str | None = Field(max_length=16)
    name: str = Field(min_length=1, max_length=80)
    sentiment: Sentiment
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("name", "reason")
    @classmethod
    def nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value


class AnalysisResult(StrictModel):
    title: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1, max_length=800)
    sentiment: Sentiment
    importance: StrictInt = Field(ge=0, le=100)
    confidence: StrictInt = Field(ge=0, le=100)
    horizon: Literal["short", "medium", "long", "unknown"]
    impacts: list[Impact] = Field(max_length=12)
    evidence: list[Annotated[str, Field(min_length=1, max_length=180)]] = Field(
        min_length=1, max_length=5
    )
    risks: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(max_length=6)
    source_status: Literal["unverified"] = "unverified"

    @field_validator("title", "summary")
    @classmethod
    def nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value

    @field_validator("evidence", "risks")
    @classmethod
    def nonblank_items(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError("items must not be blank")
        return values


class AnalysisInput(StrictModel):
    event_id: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=100_000)
    source: str = Field(default="", max_length=200)
    published_at: datetime | None = None
    is_grouped: bool = False
    input_truncated: bool = False


class ScreeningItem(StrictModel):
    event_id: str = Field(min_length=1, max_length=200)
    priority: Literal["high", "medium", "low"]
    escalate: bool
    uncertain: bool
    reason: str = Field(min_length=1, max_length=120)


class ScreeningBatch(StrictModel):
    decisions: list[ScreeningItem] = Field(min_length=1, max_length=5)


class ScreeningOutput(ScreeningBatch):
    usage_input_tokens: int | None = Field(default=None, ge=0)
    usage_output_tokens: int | None = Field(default=None, ge=0)


class ModelItem(StrictModel):
    event_id: str = Field(min_length=1, max_length=200)
    result: AnalysisResult


class AnalysisOutput(ModelItem):
    input_truncated: bool = False
    rule_version: str = "market-impact-v1"
    skill_version: str = "market-skills-v2"


class ModelBatch(StrictModel):
    """Only this envelope is requested from the model; transport metadata stays local."""

    results: list[ModelItem] = Field(max_length=5)
    skipped_event_ids: list[str] = Field(default_factory=list, max_length=5)


class BatchAnalysis(StrictModel):
    results: list[AnalysisOutput] = Field(default_factory=list, max_length=5)
    skipped_event_ids: list[str] = Field(default_factory=list, max_length=5)
    usage_input_tokens: int | None = Field(default=None, ge=0)
    usage_output_tokens: int | None = Field(default=None, ge=0)
