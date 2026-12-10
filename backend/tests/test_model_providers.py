import asyncio
import json

import httpx2
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.errors import ApiError
from app.model_tools.contracts import (
    Clarification,
    FindingDraft,
    ModelAnswer,
    ModelInput,
    ModelTurn,
    ToolCall,
)
from app.model_tools.openai import ENDPOINT, OpenAIProvider, configured_provider
from app.model_tools.providers import Limits, ModelSession, ScriptedProvider


def test_responses_adapter_sends_strict_tools_and_parses_a_tool_request() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == ENDPOINT
        assert request.headers["Authorization"] == "Bearer synthetic-key"
        payload = json.loads(request.content)
        assert payload["store"] is False
        assert payload["parallel_tool_calls"] is False
        assert payload["max_output_tokens"] == 256
        assert json.loads(payload["input"]) == {"question": "How many rows?", "observations": []}
        assert {entry["name"] for entry in payload["tools"]} == {
            "inspect_schema",
            "profile_data",
            "run_sql",
        }
        for tool in payload["tools"]:
            assert tool["strict"] and tool["parameters"]["additionalProperties"] is False
        return httpx2.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {"type": "reasoning", "summary": []},
                    {"type": "function_call", "name": "inspect_schema", "arguments": "{}"},
                ],
                "usage": {"output_tokens": 37},
            },
        )

    provider = OpenAIProvider(
        SecretStr("synthetic-key"), "fixture-model", transport=httpx2.MockTransport(handler)
    )
    session = ModelSession(provider, Limits(turn_output_tokens=256))
    turn = asyncio.run(session.step(ModelInput(question="How many rows?")))
    assert turn == ModelTurn(
        action=ToolCall(name="inspect_schema", arguments="{}"), output_tokens=37
    )


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"error": "sensitive upstream response"}, 401, "model_unavailable"),
        ({"status": "incomplete"}, 200, "model_invalid_output"),
        (
            {"status": "completed", "output": [], "usage": {"output_tokens": 0}},
            200,
            "model_invalid_output",
        ),
    ],
)
def test_upstream_errors_hide_details(body: dict[str, object], status: int, code: str) -> None:
    provider = OpenAIProvider(
        SecretStr("synthetic-key"),
        "fixture-model",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(status, json=body)),
    )
    with pytest.raises(ApiError) as failure:
        asyncio.run(provider.next_turn(ModelInput(question="Test"), max_output_tokens=128))
    assert failure.value.code == code
    assert "sensitive" not in failure.value.message and "synthetic-key" not in failure.value.message


def test_model_session_accounts_for_turns_and_token_exhaustion() -> None:
    answer = ModelTurn(action=ModelAnswer(text="Done"), output_tokens=130)

    async def scenario() -> None:
        request = ModelInput(question="Test")
        session = ModelSession(ScriptedProvider([answer, answer]), Limits(output_tokens=256))
        assert await session.step(request) == answer
        with pytest.raises(ApiError) as exhausted:
            await session.step(request)
        assert exhausted.value.code == "model_budget"
        step_limit = ModelSession(ScriptedProvider([answer, answer]), Limits(steps=1))
        await step_limit.step(request)
        with pytest.raises(ApiError) as limited:
            await step_limit.step(request)
        assert limited.value.code == "model_budget"

    asyncio.run(scenario())


def test_model_session_cancels_a_slow_provider() -> None:
    class SlowProvider:
        async def next_turn(self, request: ModelInput, *, max_output_tokens: int) -> ModelTurn:
            await asyncio.sleep(5)
            raise AssertionError("The deadline should cancel this request.")

    session = ModelSession(SlowProvider(), Limits(timeout_seconds=0.05))
    with pytest.raises(ApiError) as failure:
        asyncio.run(session.step(ModelInput(question="Test")))
    assert failure.value.code == "model_timeout"


def test_fake_provider_cannot_skip_argument_validation() -> None:
    call = ToolCall(name="inspect_schema", arguments='{"dataset_id":"different"}')
    session = ModelSession(ScriptedProvider([ModelTurn(action=call, output_tokens=1)]), Limits())
    with pytest.raises(ApiError) as failure:
        asyncio.run(session.step(ModelInput(question="Test")))
    assert failure.value.code == "tool_arguments"


def test_real_provider_requires_an_explicit_name_key_and_opt_in(settings: Settings) -> None:
    with pytest.raises(ApiError, match="Configure a model provider"):
        configured_provider(settings)
    enabled = settings.model_copy(
        update={"model_provider": "openai", "model_name": "fixture-model"}
    )
    with pytest.raises(ApiError, match="Configure a model provider"):
        configured_provider(enabled)
    assert isinstance(
        configured_provider(enabled.model_copy(update={"model_api_key": SecretStr("synthetic")})),
        OpenAIProvider,
    )


def test_responses_adapter_advertises_only_current_tools_and_decodes_clarification() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content)
        assert [item["name"] for item in payload["tools"]] == [
            "inspect_schema",
            "ask_clarification",
            "decline",
        ]
        return httpx2.Response(
            200,
            json={
                "status": "completed",
                "usage": {"output_tokens": 21},
                "output": [
                    {
                        "type": "function_call",
                        "name": "ask_clarification",
                        "arguments": '{"question":"Do you mean gross or net?"}',
                    }
                ],
            },
        )

    provider = OpenAIProvider(
        SecretStr("synthetic-key"), "fixture-model", transport=httpx2.MockTransport(handler)
    )
    turn = asyncio.run(
        provider.next_turn(
            ModelInput(question="Show sales.", allowed_tools=("inspect_schema",)),
            max_output_tokens=128,
        )
    )
    assert turn.action == Clarification(question="Do you mean gross or net?")


def test_responses_adapter_requests_references_without_numeric_values() -> None:
    result_id = "e3c2d149-2090-4cce-b2e8-75f22fcc2177"

    def handler(request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content)
        tool = next(item for item in payload["tools"] if item["name"] == "report_findings")
        item = tool["parameters"]["properties"]["references"]["items"]
        assert set(item["required"]) == {"row", "column", "result_id"}
        assert tool["strict"] and item["additionalProperties"] is False
        return httpx2.Response(
            200,
            json={
                "status": "completed",
                "usage": {"output_tokens": 20},
                "output": [
                    {
                        "type": "function_call",
                        "name": "report_findings",
                        "arguments": json.dumps(
                            {
                                "references": [{"result_id": result_id, "row": 0, "column": 0}],
                            }
                        ),
                    }
                ],
            },
        )

    provider = OpenAIProvider(
        SecretStr("synthetic-key"), "fixture-model", transport=httpx2.MockTransport(handler)
    )
    turn = asyncio.run(
        provider.next_turn(
            ModelInput(question="Count orders.", allowed_tools=("run_sql",), allow_findings=True),
            max_output_tokens=128,
        )
    )
    assert isinstance(turn.action, FindingDraft)
    assert str(turn.action.references[0].result_id) == result_id
