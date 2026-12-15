"""Independent opt-in scheduler: one urgent lane and one regular lane, two calls at most."""

import asyncio
import contextlib

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from smell.analysis.store import WORKER_LOCK, AnalysisStore, selected_profile_id
from smell.analysis.workflow import AnalysisWorkflowError, analyze_batch, screen_batch
from smell.config import get_settings
from smell.model_profiles import ModelProfilesStore
from smell.model_settings import ModelSettingsError


async def execute_lane(
    store: AnalysisStore,
    models: ModelProfilesStore,
    urgent: bool,
    *,
    screening: bool = False,
):
    preferences = await store.preferences()
    if screening and not preferences.get("screening_enabled"):
        return
    screening_enabled_at_reservation = preferences.get("screening_enabled", False)
    selection_id = (
        preferences.get("screening_profile_id") or preferences.get("normal_profile_id")
        if screening
        else selected_profile_id(
            preferences.get("normal_profile_id"), preferences.get("urgent_profile_id"), urgent
        )
    )
    try:
        selected = models.resolve(selection_id)
    except ModelSettingsError:
        if urgent:
            await store.note_model_unavailable()
        return
    values = selected.values
    if not values.enabled or not values.configured:
        if urgent:
            await store.note_model_unavailable()
        return
    reservation = await store.reserve(
        urgent,
        profile_id=selected.profile_id,
        credential_version=selected.credential_version,
        model_name=values.model_name,
        selection_id=selection_id,
        screening=screening,
    )
    if reservation is None:
        return
    call_id = reservation["call_id"]
    try:
        preferences = await store.preferences()
        current_selection = (
            preferences.get("screening_profile_id") or preferences.get("normal_profile_id")
            if screening
            else selected_profile_id(
                preferences.get("normal_profile_id"), preferences.get("urgent_profile_id"), urgent
            )
        )
        latest = models.resolve(current_selection)
    except Exception:
        await store.finish(call_id, error="模型配置在请求发起前已不可用。", not_sent=True)
        return
    try:
        # Recheck both opt-in gates after claiming. Already-sent requests cannot be unsent.
        if (
            not preferences["enabled"]
            or preferences.get("screening_enabled", False) != screening_enabled_at_reservation
            or not latest.values.enabled
            or not latest.values.configured
            or current_selection != selection_id
            or latest.profile_id != selected.profile_id
            or latest.credential_version != selected.credential_version
            or latest.values.model_name != values.model_name
            or latest.values.base_url != values.base_url
        ):
            await store.finish(call_id, error="模型请求发起前已关闭分析。", not_sent=True)
            return
        result = await (screen_batch if screening else analyze_batch)(
            reservation["items"],
            values,
            max_output_tokens=reservation["max_output_tokens"],
            timeout_seconds=90,
        )
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await store.finish(call_id, error="分析进程停止，本次额度已保守记账。")
        raise
    except AnalysisWorkflowError as exc:
        messages = {
            "analysis_output_limit": "模型输出达到上限，未生成完整结果。",
            "analysis_invalid_output": "模型结果未通过结构或原文校验。",
            "analysis_timeout": "模型分析请求超时，本次不会自动重试。",
            "analysis_connection_failed": "无法连接模型服务，请检查网络或接口地址。",
            "analysis_provider_failed": "模型服务拒绝请求，请检查模型配置或服务额度。",
        }
        await store.finish(
            call_id,
            result=exc,
            error=messages.get(exc.code, "模型分析未完成，请检查模型配置后重试。"),
        )
    except Exception:
        # Never log provider bodies, source text, endpoints or credentials.
        await store.finish(call_id, error="模型分析未完成，本次额度已保守记账，请手动重试。")
    else:
        await store.finish(call_id, result=result)


async def execute_pipeline_lane(store, models, urgent):
    await execute_lane(store, models, urgent, screening=True)
    await execute_lane(store, models, urgent)


async def run():
    settings = get_settings()
    if not settings.database_url:
        raise SystemExit("Set DATABASE_URL and initialize the schema before running analysis.")
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        connect_args={"timeout": 5, "command_timeout": 10},
    )
    store, models = AnalysisStore(engine), ModelProfilesStore(settings)
    lanes: dict[bool, asyncio.Task | None] = {True: None, False: None}
    try:
        async with engine.connect() as owner:
            acquired = await owner.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK}
            )
            await owner.commit()
            if not acquired:
                raise SystemExit("Another analysis worker already owns the scheduler lock.")
            await store.recover_interrupted()
            await store.reconcile_usage()
            await store.reconcile_queue()
            try:
                while True:
                    # A lost owner connection ends the scheduler; never continue without ownership.
                    await owner.execute(text("SELECT 1"))
                    await owner.commit()
                    await store.heartbeat()
                    await store.expire_stale()
                    await store.scan()
                    for urgent in (True, False):
                        task = lanes[urgent]
                        if task is None or task.done():
                            if task is not None:
                                # Consume task errors without logging sensitive exception details.
                                with contextlib.suppress(Exception):
                                    task.result()
                            lanes[urgent] = asyncio.create_task(
                                execute_pipeline_lane(store, models, urgent)
                            )
                    await asyncio.sleep(2)
            finally:
                for task in lanes.values():
                    if task is not None:
                        task.cancel()
                await asyncio.gather(
                    *(task for task in lanes.values() if task), return_exceptions=True
                )
                with contextlib.suppress(Exception):
                    await owner.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK}
                    )
                    await owner.commit()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
