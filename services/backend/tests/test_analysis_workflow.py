"""Run the actual LangGraph/LangChain/OpenAI adapter against an in-memory transport."""

import json
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import Mock

import httpx2 as httpx
import pytest
from langsmith import get_tracing_context
from openai import DefaultAsyncHttpxClient
from pydantic import SecretStr, ValidationError

from smell.analysis.schemas import AnalysisInput, AnalysisResult
from smell.analysis.workflow import (
    MAX_MESSAGE_CHARS,
    TIME_GUIDANCE,
    AnalysisWorkflowError,
    analyze_batch,
    estimate_input_tokens,
    output_token_limit,
)
from smell.model_settings import ModelValues


@pytest.fixture
def model_values():
    return ModelValues(
        model_name="synthetic-model",
        base_url="https://model.invalid/v1",
        api_key=SecretStr("synthetic-key"),
        enabled=True,
    )


def result(text="BTC公布网络升级。", **updates):
    values = {
        "title": "比特币网络升级线索",
        "summary": "原文称BTC将升级，影响尚不明确。",
        "sentiment": "uncertain",
        "importance": 35,
        "confidence": 45,
        "horizon": "short",
        "impacts": [
            {
                "market": "crypto",
                "symbol": "BTC",
                "name": "比特币",
                "sentiment": "uncertain",
                "reason": "原文缺少升级细节。",
            }
        ],
        "evidence": [text],
        "risks": ["消息未经独立核验。"],
        "source_status": "unverified",
    }
    return {**values, **updates}


def install_transport(monkeypatch, payload, *, usage=True, status=200, schema="ModelBatch"):
    requests = []

    def respond(request):
        assert get_tracing_context()["enabled"] is False
        requests.append(request)
        if status != 200:
            return httpx.Response(status, json={"error": {"message": "private-provider-secret"}})
        data = {
            "id": "private-response-id",
            "object": "chat.completion",
            "created": 0,
            "model": "synthetic-model",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_test",
                                "type": "function",
                                "function": {
                                    "name": schema,
                                    "arguments": json.dumps(payload, ensure_ascii=False),
                                },
                            }
                        ],
                    },
                }
            ],
        }
        if usage:
            data["usage"] = {"prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168}
        return httpx.Response(200, json=data)

    monkeypatch.setattr(
        "smell.analysis.workflow.DefaultAsyncHttpxClient",
        lambda **kwargs: DefaultAsyncHttpxClient(transport=httpx.MockTransport(respond), **kwargs),
    )
    return requests


async def test_actual_graph_and_adapter_make_one_structured_call_and_preserve_ids(
    monkeypatch,
    model_values,
):
    payload = {"results": [{"event_id": "evt-A", "result": result()}]}
    requests = install_transport(monkeypatch, payload)
    output = await analyze_batch(
        [AnalysisInput(event_id="evt-A", text="BTC公布网络升级。")],
        model_values,
    )
    assert len(requests) == 1
    sent = json.loads(requests[0].content)
    assert sent["max_completion_tokens"] == 1600
    assert sent["parallel_tool_calls"] is False
    assert sent["tools"][0]["function"]["name"] == "ModelBatch"
    assert sent["model"] == "synthetic-model"
    assert len(sent["messages"]) == 2
    assert output.results[0].event_id == "evt-A"
    assert output.results[0].result.source_status == "unverified"
    assert output.results[0].result.impacts[0].name == "Bitcoin"
    assert output.results[0].rule_version and output.results[0].skill_version
    assert (output.usage_input_tokens, output.usage_output_tokens) == (123, 45)
    assert "private-response" not in output.model_dump_json()


@pytest.mark.parametrize(
    ("published_at", "expected", "analysis_at"),
    [
        (
            datetime(2020, 1, 2, 8, 4, 5, tzinfo=timezone(timedelta(hours=8))),
            "2020-01-02T00:04:05Z",
            "2026-12-31T23:59:59Z",
        ),
        (datetime(2020, 1, 2, 0, 4, 5), "2020-01-02T00:04:05Z", "2027-01-01T00:00:00Z"),
        (None, None, "2027-01-01T00:00:00Z"),
        (datetime(2030, 1, 2, tzinfo=UTC), "2030-01-02T00:00:00Z", "2027-01-01T00:00:00Z"),
    ],
)
async def test_publication_time_and_current_time_are_sent_and_fully_reserved(
    monkeypatch, model_values, published_at, expected, analysis_at
):
    item = AnalysisInput(event_id="history", text="BTC公布网络升级。", published_at=published_at)
    reservation = estimate_input_tokens([item])
    monkeypatch.setattr("smell.analysis.workflow._analysis_time", lambda: analysis_at)
    requests = install_transport(
        monkeypatch, {"results": [{"event_id": item.event_id, "result": result()}]}
    )
    output = await analyze_batch([item], model_values)
    assert len(requests) == 1
    sent = json.loads(requests[0].content)
    context = json.loads(sent["messages"][1]["content"])
    assert context["analysis_at"] == analysis_at
    assert context["items"][0]["published_at"] == expected
    assert TIME_GUIDANCE in sent["messages"][0]["content"]
    assert "不当成即时新闻" in TIME_GUIDANCE and "时间不确定" in TIME_GUIDANCE
    assert output.results[0].skill_version == "market-skills-v2"
    actual = json.dumps(
        {"messages": sent["messages"], "tools": sent["tools"]},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert reservation >= len(actual.encode("utf-8")) + 256
    # Estimation never reads the clock, so a later request cannot change its byte allowance.
    monkeypatch.setattr(
        "smell.analysis.workflow._analysis_time", Mock(side_effect=AssertionError("no clock"))
    )
    assert estimate_input_tokens([item]) == reservation


async def test_skipped_batch_never_constructs_a_model(monkeypatch, model_values):
    factory = Mock(side_effect=AssertionError("must not call"))
    monkeypatch.setattr("smell.analysis.workflow.init_chat_model", factory)
    output = await analyze_batch(
        [
            AnalysisInput(event_id="ad", text="私信加入VIP付费股票群，每月199元。"),
            AnalysisInput(event_id="chat", text="今晚吃什么？"),
        ],
        model_values,
    )
    assert output.results == [] and output.skipped_event_ids == ["ad", "chat"]
    assert output.usage_input_tokens == output.usage_output_tokens == 0
    factory.assert_not_called()


async def test_five_events_share_one_call_and_mixed_asset_directions_are_preserved(
    monkeypatch, model_values
):
    text = "BTC资金流入，NVDA营收下滑。"
    mixed = result(
        text=text,
        sentiment="mixed",
        impacts=[
            {
                "market": "crypto",
                "symbol": "BTC",
                "name": "Bitcoin",
                "sentiment": "bullish",
                "reason": "原文称资金流入。",
            },
            {
                "market": "us_stock",
                "symbol": "NVDA",
                "name": "NVIDIA",
                "sentiment": "bearish",
                "reason": "原文称营收下滑。",
            },
        ],
    )
    items = [
        AnalysisInput(
            event_id=f"event-{i}", text=text, published_at=datetime(2020, 1, i + 1, tzinfo=UTC)
        )
        for i in range(5)
    ]
    # Deliberately reverse response order: validation restores the input order.
    payload = {
        "results": [{"event_id": item.event_id, "result": mixed} for item in reversed(items)]
    }
    requests = install_transport(monkeypatch, payload)
    output = await analyze_batch(items, model_values)
    assert len(requests) == 1
    sent = json.loads(requests[0].content)
    assert sent["max_completion_tokens"] == 8000
    context = json.loads(sent["messages"][1]["content"])
    assert [item["published_at"] for item in context["items"]] == [
        f"2020-01-0{i + 1}T00:00:00Z" for i in range(5)
    ]
    actual = json.dumps(
        {"messages": sent["messages"], "tools": sent["tools"]},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert estimate_input_tokens(items) >= len(actual.encode("utf-8")) + 256
    assert [item.event_id for item in output.results] == [item.event_id for item in items]
    assert {impact.sentiment for impact in output.results[0].result.impacts} == {
        "bullish",
        "bearish",
    }


async def test_market_only_unknown_direction_is_allowed(monkeypatch, model_values):
    text = "美联储发布利率声明。"
    neutral = result(
        text=text,
        impacts=[
            {
                "market": "market",
                "symbol": None,
                "name": "宏观市场",
                "sentiment": "uncertain",
                "reason": "原文未说明政策变化。",
            }
        ],
        horizon="unknown",
    )
    requests = install_transport(
        monkeypatch, {"results": [{"event_id": "macro", "result": neutral}]}
    )
    output = await analyze_batch([AnalysisInput(event_id="macro", text=text)], model_values)
    assert len(requests) == 1
    assert output.results[0].result.impacts[0].symbol is None


@pytest.mark.parametrize(
    "payload",
    [
        {"results": [{"event_id": "wrong", "result": result()}]},
        {
            "results": [
                {"event_id": "evt", "result": result()},
                {"event_id": "evt", "result": result()},
            ]
        },
        {"results": [{"event_id": "evt", "result": result(evidence=["fabricated quote"])}]},
        {"results": [{"event_id": "evt", "result": result(evidence=[""])}]},
        {"results": [{"event_id": "evt", "result": result(evidence=[" \n "])}]},
        {"results": [{"event_id": "evt", "result": result(importance=101)}]},
        {"results": [{"event_id": "evt", "result": result(source_status="verified")}]},
        {
            "results": [
                {
                    "event_id": "evt",
                    "result": result(
                        impacts=[
                            {
                                "market": "crypto",
                                "symbol": "FAKE",
                                "name": "Invented token",
                                "sentiment": "bullish",
                                "reason": "fabricated",
                            }
                        ]
                    ),
                }
            ]
        },
    ],
)
async def test_invalid_output_fails_closed_keeps_usage_and_never_retries(
    monkeypatch,
    model_values,
    payload,
):
    requests = install_transport(monkeypatch, payload)
    with pytest.raises(AnalysisWorkflowError) as failure:
        await analyze_batch([AnalysisInput(event_id="evt", text="BTC公布网络升级。")], model_values)
    assert failure.value.code == "analysis_invalid_output"
    assert (failure.value.usage_input_tokens, failure.value.usage_output_tokens) == (123, 45)
    assert len(requests) == 1 and "fabricated" not in str(failure.value)


async def test_truncation_is_explicit_evidence_bounded_and_confidence_capped(
    monkeypatch, model_values
):
    text = "BTC公布网络升级。" + "这是尚未独立核实的补充说明。" * 200
    requests = install_transport(
        monkeypatch, {"results": [{"event_id": "evt", "result": result(confidence=99)}]}
    )
    output = await analyze_batch([AnalysisInput(event_id="evt", text=text)], model_values)
    sent = json.loads(json.loads(requests[0].content)["messages"][1]["content"])["items"][0]
    assert len(sent["text"]) == MAX_MESSAGE_CHARS and sent["input_truncated"]
    item = output.results[0]
    assert item.input_truncated and item.result.confidence == 60
    assert "截断" in item.result.risks[0]


async def test_unknown_usage_stays_unknown_and_provider_errors_are_safe(monkeypatch, model_values):
    requests = install_transport(
        monkeypatch, {"results": [{"event_id": "evt", "result": result()}]}, usage=False
    )
    output = await analyze_batch(
        [AnalysisInput(event_id="evt", text="BTC公布网络升级。")], model_values
    )
    assert output.usage_input_tokens is None and output.usage_output_tokens is None
    assert len(requests) == 1
    requests = install_transport(monkeypatch, {}, status=401)
    with pytest.raises(AnalysisWorkflowError) as failure:
        await analyze_batch([AnalysisInput(event_id="evt", text="BTC公布网络升级。")], model_values)
    assert failure.value.code == "analysis_provider_failed"
    assert len(requests) == 1 and "private" not in str(failure.value)


async def test_batch_id_limits_and_disabled_model_prevent_calls(monkeypatch, model_values):
    factory = Mock(side_effect=AssertionError("must not call"))
    monkeypatch.setattr("smell.analysis.workflow.init_chat_model", factory)
    item = AnalysisInput(event_id="evt", text="BTC公布网络升级。")
    for items in [[], [item, item], [item] * 6]:
        with pytest.raises(AnalysisWorkflowError, match="批次"):
            await analyze_batch(items, model_values)
    with pytest.raises(AnalysisWorkflowError, match="允许模型分析"):
        await analyze_batch([item], model_values.model_copy(update={"enabled": False}))
    factory.assert_not_called()


def test_bounded_schema_and_local_reservation_fit_short_urgent_case():
    with pytest.raises(ValidationError):
        AnalysisResult.model_validate(result(confidence=True))
    with pytest.raises(ValidationError):
        AnalysisResult.model_validate(result(title="x" * 101))
    items = [AnalysisInput(event_id="evt", text="BTC被盗。")]
    assert estimate_input_tokens(items) + output_token_limit(1) < 6500
    assert output_token_limit(5) == 8000


async def test_model_can_skip_low_value_without_fabricating_report(monkeypatch, model_values):
    requests = install_transport(monkeypatch, {"results": [], "skipped_event_ids": ["skip"]})
    output = await analyze_batch(
        [AnalysisInput(event_id="skip", text="BTC公布网络升级。")], model_values
    )
    assert len(requests) == 1 and output.results == []
    assert output.skipped_event_ids == ["skip"]
    assert output.usage_input_tokens == 123


async def test_reasoning_models_use_low_effort(monkeypatch, model_values):
    requests = install_transport(monkeypatch, {"results": [], "skipped_event_ids": ["skip"]})
    await analyze_batch(
        [AnalysisInput(event_id="skip", text="BTC公布网络升级。")],
        model_values.model_copy(update={"model_name": "gpt-5"}),
    )
    assert json.loads(requests[0].content)["reasoning_effort"] == "low"


def test_truncated_output_reports_specific_error_and_preserves_usage():
    from types import SimpleNamespace

    from smell.analysis.workflow import _validate_response

    with pytest.raises(AnalysisWorkflowError) as failure:
        _validate_response(
            {
                "response": {
                    "raw": SimpleNamespace(
                        response_metadata={"finish_reason": "length"},
                        usage_metadata={"input_tokens": 100, "output_tokens": 1600},
                    )
                }
            }
        )
    assert failure.value.code == "analysis_output_limit"
    assert failure.value.usage_output_tokens == 1600
