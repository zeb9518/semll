import json

import pytest
from test_analysis_workflow import install_transport, model_values  # noqa: F401

from smell.analysis.schemas import AnalysisInput
from smell.analysis.workflow import AnalysisWorkflowError, estimate_input_tokens, screen_batch


def decision(event_id="one", **changes):
    return dict(
        event_id=event_id,
        priority="low",
        escalate=False,
        uncertain=False,
        reason="无实质新增细节",
        **changes,
    )


async def test_screening_bounded_prompt_and_usage(monkeypatch, model_values):  # noqa: F811
    requests = install_transport(monkeypatch, {"decisions": [decision()]}, schema="ScreeningBatch")
    items = [AnalysisInput(event_id="one", text="BTC公布网络升级。", source="测试来源")]
    output = await screen_batch(items, model_values, max_output_tokens=400)
    assert output.decisions[0].escalate is False
    assert output.usage_input_tokens == 123
    assert output.usage_output_tokens == 45
    payload = json.loads(requests[0].content)
    assert payload["max_completion_tokens"] == 400
    assert payload["tools"][0]["function"]["name"] == "ScreeningBatch"
    assert "测试来源" in payload["messages"][1]["content"]
    assert estimate_input_tokens(items, screening=True) < estimate_input_tokens(items)


@pytest.mark.parametrize(
    "decisions",
    [
        [],
        [decision("unknown")],
        [decision(), decision()],
        [{**decision(), "reason": " "}],
    ],
)
async def test_invalid_screening_keeps_usage(monkeypatch, model_values, decisions):  # noqa: F811
    install_transport(monkeypatch, {"decisions": decisions}, schema="ScreeningBatch")
    with pytest.raises(AnalysisWorkflowError) as error:
        await screen_batch([AnalysisInput(event_id="one", text="BTC公布网络升级。")], model_values)
    assert error.value.code == "analysis_invalid_output"
    assert error.value.usage_input_tokens == 123
