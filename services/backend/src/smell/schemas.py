from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=20_000)
    source: str = Field(default="manual", min_length=1, max_length=200)
    mode: Literal["demo", "live"] = "demo"

    @field_validator("text")
    @classmethod
    def nonblank_text(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("text must contain non-whitespace characters")
        return text


class AnalysisContent(BaseModel):
    title: str = Field(max_length=200)
    summary: str = Field(max_length=4000)
    category: Literal["macro", "stock", "industry", "crypto", "other"] = "other"
    importance: int = Field(default=0, ge=0, le=100)
    related_symbols: list[str] = Field(default_factory=list, max_length=30)
    source_status: Literal["unverified", "reported", "official"] = "unverified"


class AnalysisResponse(BaseModel):
    mode: Literal["demo", "live"]
    source: str
    content: AnalysisContent
    workflow: list[str]
    model: str | None
    persisted: bool = False
    notice: str


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    app: str = "smell"
    version: str = "0.1.0"


class EventsResponse(BaseModel):
    items: list[dict] = Field(default_factory=list)
    total: int = 0
    mode: Literal["scaffold"] = "scaffold"


class SystemResponse(BaseModel):
    app: str = "smell"
    mode: Literal["scaffold"] = "scaffold"
    versions: dict[str, str]
    integrations: dict[str, str]
    capabilities: dict[str, bool]
