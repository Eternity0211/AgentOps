"""Protocol and authority checks for the bounded production JSON model transport."""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, SecretStr

from agentops_incident_commander.infrastructure.production_model import (
    DeepSeekDiagnosisTransport,
    ModelCompletion,
    ModelFailureCode,
    ProductionModelFailure,
)


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    count: int


def _envelope() -> dict[str, Any]:
    return {
        "model": "deepseek-flash",
        "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": '{"count":2}'}}
        ],
        "usage": {
            "prompt_tokens": 12,
            "prompt_cache_hit_tokens": 4,
            "completion_tokens": 6,
            "total_tokens": 18,
            "completion_tokens_details": {"reasoning_tokens": 1},
        },
    }


async def _call(
    transport: DeepSeekDiagnosisTransport, *, context: str = "{}"
) -> ModelCompletion[Proposal]:
    return await transport.complete(
        instructions="Return a JSON object.",
        context=context,
        output_schema=Proposal,
        max_output_tokens=32,
    )


@pytest.mark.anyio
async def test_production_model_uses_one_fixed_request_and_validates_usage() -> None:
    requests: list[httpx.Request] = []

    def receive(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_envelope())

    transport = DeepSeekDiagnosisTransport(
        SecretStr("fixture-secret"), transport=httpx.MockTransport(receive)
    )
    result = await _call(transport)
    assert result.proposal == Proposal(count=2)
    assert (
        result.usage.total_tokens,
        result.usage.cached_input_tokens,
        result.usage.reasoning_tokens,
    ) == (18, 4, 1)
    (request,) = requests
    assert request.url == "https://api.deepseek.com/chat/completions"
    assert request.headers["Authorization"] == "Bearer fixture-secret"
    payload = json.loads(request.content)
    assert "tools" not in payload and payload["max_tokens"] == 32
    assert [message["role"] for message in payload["messages"]] == ["system", "user"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("change", "code"),
    [
        (
            lambda x: x["choices"][0].update(finish_reason="length"),
            ModelFailureCode.INCOMPLETE_OUTPUT,
        ),
        (
            lambda x: x["choices"][0].update(finish_reason="content_filter"),
            ModelFailureCode.MODEL_REFUSED,
        ),
        (lambda x: x["choices"][0]["message"].update(content=" "), ModelFailureCode.INVALID_OUTPUT),
        (
            lambda x: x["choices"][0]["message"].update(content='{"count":"2"}'),
            ModelFailureCode.INVALID_OUTPUT,
        ),
        (
            lambda x: x["choices"][0]["message"].update(content='{"count":2,"count":3}'),
            ModelFailureCode.INVALID_OUTPUT,
        ),
        (
            lambda x: x["choices"][0]["message"].update(content='{"count":NaN}'),
            ModelFailureCode.INVALID_OUTPUT,
        ),
        (
            lambda x: x["choices"][0]["message"].update(tool_calls=[{"name": "fixture"}]),
            ModelFailureCode.INVALID_OUTPUT,
        ),
        (
            lambda x: x["usage"].update(server_tool_use={"searches": 1}),
            ModelFailureCode.INVALID_OUTPUT,
        ),
        (lambda x: x["usage"].update(total_tokens=17), ModelFailureCode.INVALID_USAGE),
        (lambda x: x["usage"].update(prompt_tokens=True), ModelFailureCode.INVALID_USAGE),
        (lambda x: x.update(usage=None), ModelFailureCode.INVALID_USAGE),
        (lambda x: x["usage"].update(completion_tokens_details=[]), ModelFailureCode.INVALID_USAGE),
        (
            lambda x: x["choices"][0]["message"].update(content=None),
            ModelFailureCode.INVALID_OUTPUT,
        ),
        (
            lambda x: x["choices"][0]["message"].update(content="[]"),
            ModelFailureCode.INVALID_OUTPUT,
        ),
    ],
)
async def test_production_model_refuses_invalid_envelopes(
    change: Callable[[dict[str, Any]], None], code: ModelFailureCode
) -> None:
    envelope = _envelope()
    change(envelope)
    model = DeepSeekDiagnosisTransport(
        SecretStr("fixture-secret"),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=envelope)),
    )
    with pytest.raises(ProductionModelFailure, match=f"^{code.value}$") as failure:
        await _call(model)
    assert (failure.value.usage is None) == (code is ModelFailureCode.INVALID_USAGE)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("response", "code"),
    [
        (
            httpx.Response(302, headers={"Location": "https://example.test"}),
            ModelFailureCode.PROVIDER_REJECTED,
        ),
        (
            httpx.Response(429, text="provider private detail"),
            ModelFailureCode.PROVIDER_UNAVAILABLE,
        ),
        (httpx.Response(200, content=b"x" * (128 * 1024 + 1)), ModelFailureCode.RESPONSE_LIMIT),
        (
            httpx.Response(200, headers={"Content-Encoding": "gzip"}),
            ModelFailureCode.INVALID_OUTPUT,
        ),
        (
            httpx.Response(200, json={**_envelope(), "model": "wrong-model"}),
            ModelFailureCode.INVALID_OUTPUT,
        ),
        (httpx.Response(200, json={**_envelope(), "choices": []}), ModelFailureCode.INVALID_OUTPUT),
        (
            httpx.Response(200, json={**_envelope(), "choices": [{}]}),
            ModelFailureCode.INVALID_OUTPUT,
        ),
    ],
)
async def test_production_model_rejects_http_failures_without_following_or_retrying(
    response: httpx.Response, code: ModelFailureCode
) -> None:
    requests = 0

    def receive(_: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return response

    model = DeepSeekDiagnosisTransport(
        SecretStr("fixture-secret"), transport=httpx.MockTransport(receive)
    )
    with pytest.raises(ProductionModelFailure, match=f"^{code.value}$"):
        await _call(model)
    assert requests == 1


@pytest.mark.anyio
async def test_production_model_timeout_does_not_swallow_cancellation() -> None:
    sent = asyncio.Event()

    async def receive(_: httpx.Request) -> httpx.Response:
        sent.set()
        await asyncio.Event().wait()
        raise AssertionError("request must end")

    model = DeepSeekDiagnosisTransport(
        SecretStr("fixture-secret"), timeout_seconds=0.1, transport=httpx.MockTransport(receive)
    )
    with pytest.raises(ProductionModelFailure, match=r"^TIMEOUT$"):
        await _call(model)
    sent.clear()
    task = asyncio.create_task(_call(model))
    await asyncio.wait_for(sent.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ProductionModelFailure, match=r"^REQUEST_LIMIT$"):
        await _call(model, context="界" * 24000)


def test_production_model_rejects_invalid_secret_without_echoing_it() -> None:
    with pytest.raises(ValueError, match=r"^model API key is invalid$"):
        DeepSeekDiagnosisTransport(SecretStr("bad\r\nfixture"))

    with pytest.raises(ValueError, match="model timeout must be"):
        DeepSeekDiagnosisTransport(SecretStr("fixture-secret"), timeout_seconds=0)


@pytest.mark.anyio
async def test_production_model_classifies_network_failure_and_checks_request_limits() -> None:
    calls = 0

    def fail(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("private network detail", request=request)

    model = DeepSeekDiagnosisTransport(
        SecretStr("fixture-secret"), transport=httpx.MockTransport(fail)
    )
    with pytest.raises(ProductionModelFailure, match=r"^REQUEST_LIMIT$"):
        await _call(model, context="")
    assert calls == 0
    with pytest.raises(ProductionModelFailure, match=r"^PROVIDER_UNAVAILABLE$"):
        await _call(model)
    assert calls == 1


@pytest.mark.anyio
async def test_production_model_records_tokens_on_provider_output_budget_violation() -> None:
    envelope = _envelope()
    envelope["usage"].update(completion_tokens=33, total_tokens=45)
    model = DeepSeekDiagnosisTransport(
        SecretStr("fixture-secret"),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=envelope)),
    )
    with pytest.raises(ProductionModelFailure, match=r"^INVALID_USAGE$") as failure:
        await _call(model)
    assert failure.value.usage is not None and failure.value.usage.output_tokens == 33
