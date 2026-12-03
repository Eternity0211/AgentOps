"""Restricted JSON proposal transport for the production Diagnosis worker."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
from typing import Never

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from agentops_incident_commander.domain import (
    InvalidDomainValueError,
    ModelTokenUsage,
    Sha256Digest,
)

_ENDPOINT = "https://api.deepseek.com/chat/completions"
MODEL_NAME = "deepseek-flash"
_MAX_REQUEST_BYTES = 128 * 1024
_MAX_RESPONSE_BYTES = 128 * 1024
_MAX_OUTPUT_TOKENS = 4096


class ModelFailureCode(StrEnum):
    REQUEST_LIMIT = "REQUEST_LIMIT"
    RESPONSE_LIMIT = "RESPONSE_LIMIT"
    PROVIDER_REJECTED = "PROVIDER_REJECTED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    MODEL_REFUSED = "MODEL_REFUSED"
    INCOMPLETE_OUTPUT = "INCOMPLETE_OUTPUT"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    INVALID_USAGE = "INVALID_USAGE"
    BUDGET_OVERRUN = "BUDGET_OVERRUN"
    INVOCATION_FAILED = "INVOCATION_FAILED"


class ProductionModelFailure(RuntimeError):
    """Persistable classification and, where present, verified provider usage."""

    def __init__(self, code: ModelFailureCode, usage: ModelTokenUsage | None = None) -> None:
        super().__init__(code.value)
        self.code = code
        self.usage = usage


@dataclass(frozen=True, slots=True)
class ModelCompletion[T: BaseModel]:
    proposal: T
    usage: ModelTokenUsage


@dataclass(frozen=True, slots=True)
class PreparedModelRequest:
    instructions: str = field(repr=False)
    context: str = field(repr=False)
    max_output_tokens: int
    body: bytes = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "body", _encode_request(self.instructions, self.context, self.max_output_tokens)
        )

    @property
    def fingerprint(self) -> Sha256Digest:
        return Sha256Digest(sha256(self.body).hexdigest())


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON key")
        result[name] = value
    return result


def _invalid_constant(_: str) -> Never:
    raise ValueError("non-JSON numeric constant")


def _usage(envelope: dict[str, object], *, max_output_tokens: int) -> ModelTokenUsage:
    try:
        usage = envelope["usage"]
        if not isinstance(usage, dict):
            raise ValueError
        details = usage.get("completion_tokens_details", {})
        if not isinstance(details, dict):
            raise ValueError
        result = ModelTokenUsage(
            input_tokens=usage["prompt_tokens"],
            output_tokens=usage["completion_tokens"],
            cached_input_tokens=usage["prompt_cache_hit_tokens"],
            reasoning_tokens=details.get("reasoning_tokens", 0),
            total_tokens=usage["total_tokens"],
        )
    except (KeyError, ValueError, InvalidDomainValueError):
        raise ProductionModelFailure(ModelFailureCode.INVALID_USAGE) from None
    if result.output_tokens > max_output_tokens:
        raise ProductionModelFailure(ModelFailureCode.INVALID_USAGE, result)
    return result


class DeepSeekDiagnosisTransport:
    """One bounded provider call per invocation. The caller owns prompt and audit authority."""

    def __init__(
        self,
        api_key: SecretStr,
        *,
        timeout_seconds: float = 20,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        key = api_key.get_secret_value()
        if (
            not 1 <= len(key) <= 4096
            or not key.isascii()
            or any(not 33 <= ord(c) <= 126 for c in key)
        ):
            raise ValueError("model API key is invalid")
        if not 0.1 <= timeout_seconds <= 60:
            raise ValueError("model timeout must be between 0.1 and 60 seconds")
        self._key = api_key
        self._timeout = timeout_seconds
        self._transport = transport

    async def complete[T: BaseModel](
        self,
        *,
        instructions: str,
        context: str,
        output_schema: type[T],
        max_output_tokens: int,
    ) -> ModelCompletion[T]:
        request = self.prepare(instructions, context, max_output_tokens=max_output_tokens)
        return await self.send(request, output_schema)

    @staticmethod
    def prepare(instructions: str, context: str, *, max_output_tokens: int) -> PreparedModelRequest:
        return PreparedModelRequest(instructions, context, max_output_tokens)

    async def send[T: BaseModel](
        self, request: PreparedModelRequest, output_schema: type[T]
    ) -> ModelCompletion[T]:
        body = await self._request(request.body)
        return _decode(body, output_schema, request.max_output_tokens)

    async def _request(self, payload: bytes) -> bytes:
        try:
            async with (
                asyncio.timeout(self._timeout),
                httpx.AsyncClient(
                    timeout=self._timeout,
                    follow_redirects=False,
                    trust_env=False,
                    transport=self._transport,
                ) as client,
                client.stream(
                    "POST",
                    _ENDPOINT,
                    content=payload,
                    headers={
                        "Authorization": f"Bearer {self._key.get_secret_value()}",
                        "Content-Type": "application/json",
                        "Accept-Encoding": "identity",
                    },
                ) as response,
            ):
                if response.status_code != 200:
                    code = (
                        ModelFailureCode.PROVIDER_UNAVAILABLE
                        if response.status_code == 429 or response.status_code >= 500
                        else ModelFailureCode.PROVIDER_REJECTED
                    )
                    raise ProductionModelFailure(code)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ProductionModelFailure(ModelFailureCode.INVALID_OUTPUT)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise ProductionModelFailure(ModelFailureCode.RESPONSE_LIMIT)
                    body.extend(chunk)
                return bytes(body)
        except (TimeoutError, httpx.TimeoutException):
            raise ProductionModelFailure(ModelFailureCode.TIMEOUT) from None
        except httpx.HTTPError:
            raise ProductionModelFailure(ModelFailureCode.PROVIDER_UNAVAILABLE) from None


def _encode_request(instructions: str, context: str, max_output_tokens: int) -> bytes:
    if (
        type(max_output_tokens) is not int
        or not 1 <= max_output_tokens <= _MAX_OUTPUT_TOKENS
        or not 1 <= len(instructions) <= _MAX_REQUEST_BYTES
        or not 1 <= len(context) <= _MAX_REQUEST_BYTES
    ):
        raise ProductionModelFailure(ModelFailureCode.REQUEST_LIMIT)
    payload = json.dumps(
        {
            "model": MODEL_NAME,
            "thinking": {"type": "disabled"},
            "temperature": 0,
            "top_p": 1,
            "max_tokens": max_output_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": context},
            ],
        },
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("ascii")
    if len(payload) > _MAX_REQUEST_BYTES:
        raise ProductionModelFailure(ModelFailureCode.REQUEST_LIMIT)
    return payload


def _decode[T: BaseModel](
    body: bytes, schema: type[T], max_output_tokens: int
) -> ModelCompletion[T]:
    try:
        envelope = json.loads(
            body, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
        )
        if not isinstance(envelope, dict) or envelope.get("model") != MODEL_NAME:
            raise ValueError
        choices = envelope.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ValueError
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise ValueError
    except (ValueError, RecursionError):
        raise ProductionModelFailure(ModelFailureCode.INVALID_OUTPUT) from None
    usage = _usage(envelope, max_output_tokens=max_output_tokens)
    if message.get("refusal") or choice.get("finish_reason") == "content_filter":
        raise ProductionModelFailure(ModelFailureCode.MODEL_REFUSED, usage)
    if any(message.get(field) for field in ("tool_calls", "function_call", "server_tool_calls")):
        raise ProductionModelFailure(ModelFailureCode.INVALID_OUTPUT, usage)
    if envelope["usage"].get("server_tool_use"):
        raise ProductionModelFailure(ModelFailureCode.INVALID_OUTPUT, usage)
    if choice.get("finish_reason") != "stop":
        raise ProductionModelFailure(ModelFailureCode.INCOMPLETE_OUTPUT, usage)
    content = message.get("content")
    if not isinstance(content, str):
        raise ProductionModelFailure(ModelFailureCode.INVALID_OUTPUT, usage)
    try:
        parsed = json.loads(
            content, object_pairs_hook=_unique_object, parse_constant=_invalid_constant
        )
        if not isinstance(parsed, dict):
            raise ValueError
        proposal = schema.model_validate_json(content, strict=True)
    except (ValueError, RecursionError, ValidationError):
        raise ProductionModelFailure(ModelFailureCode.INVALID_OUTPUT, usage) from None
    return ModelCompletion(proposal, usage)
