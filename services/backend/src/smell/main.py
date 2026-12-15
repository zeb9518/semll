import asyncio
import json
import logging
import platform
from contextlib import asynccontextmanager, suppress
from importlib.metadata import version

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from smell.analysis.api import router as analysis_router
from smell.analysis.store import AnalysisStore
from smell.config import get_settings
from smell.message_settings import router as message_settings_router
from smell.messages import router as messages_router
from smell.model_profiles import ModelProfilesStore
from smell.model_profiles import router as model_profiles_router
from smell.model_settings import ModelSettingsError, ModelSettingsStore, settings_http_error
from smell.model_settings import router as model_settings_router
from smell.queue_retention import QueueRetention
from smell.repository import SourceRepository
from smell.retention import RetentionStore
from smell.retention import router as retention_router
from smell.schemas import (
    AnalysisResponse,
    HealthResponse,
    PreviewRequest,
    SystemResponse,
)
from smell.telegram import TelegramManager
from smell.telegram import router as telegram_router
from smell.workflow import ModelNotConfiguredError, analyze_preview

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.model_profiles = ModelProfilesStore(settings)
    try:
        app.state.model_profiles.initialize()
    except ModelSettingsError:
        # Analysis configuration must not interrupt ingestion or Telegram sessions.
        # Profile reads still fail closed; no fallback can resurrect a previous key.
        logger.warning("Model profiles unavailable; AI analysis remains unavailable.")
    repository = SourceRepository(settings)
    telegram = TelegramManager(settings, repository)
    app.state.repository = repository
    app.state.telegram = telegram
    app.state.model_settings = ModelSettingsStore(settings)
    app.state.analysis = AnalysisStore(repository.engine)
    app.state.retention = RetentionStore(repository.engine)
    app.state.queue_retention = QueueRetention.from_settings(settings)
    cleanup_task = asyncio.create_task(app.state.retention.run())
    queue_cleanup_task = asyncio.create_task(app.state.queue_retention.run(app.state.retention))
    try:
        await telegram.start()
        yield
    finally:
        queue_cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await queue_cleanup_task
        await app.state.queue_retention.close()
        cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup_task
        await telegram.close()
        await repository.close()


app = FastAPI(
    title="smell API",
    version="0.1.0",
    description="Financial intelligence foundation",
    docs_url="/api/v1/docs",
    redoc_url="/api/v1/redoc",
    openapi_url="/api/v1/openapi.json",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["Content-Type", "Last-Event-ID", "X-Smell-Request"],
)
app.include_router(telegram_router)
app.include_router(messages_router)
app.include_router(model_settings_router)
app.include_router(message_settings_router)
app.include_router(retention_router)
app.include_router(analysis_router)
app.include_router(model_profiles_router)


@app.get("/api/v1/health", response_model=HealthResponse, tags=["system"])
def health() -> HealthResponse:
    """Process liveness only; this does not assert database/collector readiness."""
    return HealthResponse()


@app.get("/api/v1/system", response_model=SystemResponse, tags=["system"])
def system(request: Request) -> SystemResponse:
    try:
        settings = request.app.state.model_settings.runtime_settings(get_settings())
    except ModelSettingsError as exc:
        raise settings_http_error(exc) from None
    return SystemResponse(
        versions={
            "python": platform.python_version(),
            **{name: version(name) for name in ("fastapi", "langchain", "langgraph", "pydantic")},
        },
        integrations={
            "postgresql": "configured_unverified" if settings.database_url else "not_configured",
            "redis": "configured_unverified" if settings.redis_url else "not_configured",
            "model": "configured_unverified" if settings.live_model_configured else "demo_only",
            "telegram": "web_login_available",
        },
        capabilities={
            "demo_workflow": True,
            "live_model_configured": settings.live_model_configured,
            "persistent_events_api": bool(settings.database_url),
            "authentication": False,
            "budget_enforcement": False,
        },
    )


@app.post("/api/v1/analysis/preview", response_model=AnalysisResponse, tags=["analysis"])
async def preview(body: PreviewRequest, request: Request) -> AnalysisResponse:
    try:
        settings = get_settings()
        if body.mode == "live":
            settings = request.app.state.model_settings.runtime_settings(settings)
        return await analyze_preview(body, settings)
    except ModelSettingsError as exc:
        raise settings_http_error(exc) from None
    except ModelNotConfiguredError as exc:
        raise HTTPException(
            status_code=503, detail={"code": "model_not_configured", "message": str(exc)}
        ) from exc
    except Exception as exc:
        # Don't expose provider URLs, credentials or echoed source text in client errors.
        logger.error("Preview failed with %s", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail={
                "code": "analysis_failed",
                "message": "Analysis provider failed; check server configuration.",
            },
        ) from exc


@app.get("/api/v1/stream", tags=["system"])
async def stream(request: Request) -> StreamingResponse:
    """Connection scaffold only: status plus heartbeats, no durable event replay yet."""

    async def messages():
        yield f"event: status\ndata: {json.dumps({'mode': 'scaffold', 'app': 'smell'})}\n\n"
        while not await request.is_disconnected():
            await asyncio.sleep(15)
            yield ": heartbeat\n\n"

    return StreamingResponse(
        messages(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
