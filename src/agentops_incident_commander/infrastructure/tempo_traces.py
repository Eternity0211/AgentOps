"""Tenant-bound Tempo search and trace retrieval for the read-only traces tool."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import ssl
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import SecretStr

from agentops_incident_commander.domain import InvalidDomainValueError, TenantId, as_utc

from .telemetry_http import TelemetryReadEndpoint, TelemetryReadError, unique_json_object
from .tool_adapters import (
    MAX_TRACE_QUERY_SPANS,
    MAX_TRACE_QUERY_TRACES,
    MAX_TRACE_QUERY_WINDOW,
    QueryTracesAdapter,
    TraceBackendResult,
    TraceBackendSpan,
    TraceQuery,
    TraceStatus,
    TraceStatusFilter,
)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SECOND = timedelta(seconds=1)
_SERVICE = re.compile(r"[a-z][a-z0-9-]{0,127}")
_ORGANIZATION = re.compile(r"[a-zA-Z0-9_-]{1,150}")
_SCOPE_ATTRIBUTES = {"service.name", "deployment.environment", "agentops.tenant"}
_STATUS = {
    0: TraceStatus.UNSET,
    1: TraceStatus.OK,
    2: TraceStatus.ERROR,
    "STATUS_CODE_UNSET": TraceStatus.UNSET,
    "STATUS_CODE_OK": TraceStatus.OK,
    "STATUS_CODE_ERROR": TraceStatus.ERROR,
}


class TempoQueryFailure(RuntimeError):
    """A fixed failure without remote endpoints, request data or payloads."""


class TempoTraceBackend:
    def __init__(
        self,
        origin: str,
        tenant_id: TenantId,
        organization: str,
        *,
        scopes: frozenset[tuple[str, str]],
        bearer_token: SecretStr | None = None,
        timeout_seconds: float = 8,
        ssl_context: ssl.SSLContext | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if (
            not isinstance(tenant_id, TenantId)
            or not _ORGANIZATION.fullmatch(organization)
            or not 1 <= len(scopes) <= 256
            or any(
                not _SERVICE.fullmatch(service) or environment not in {"production", "staging"}
                for service, environment in scopes
            )
        ):
            raise InvalidDomainValueError("Tempo deployment scope is invalid")
        self._search = TelemetryReadEndpoint(
            origin,
            "/api/search",
            max_reply_bytes=512 * 1024,
            bearer_token=bearer_token,
            timeout_seconds=timeout_seconds,
            ssl_context=ssl_context,
            transport=transport,
        )
        self._details = TelemetryReadEndpoint(
            origin,
            "/api/v2/traces",
            max_reply_bytes=512 * 1024,
            bearer_token=bearer_token,
            timeout_seconds=timeout_seconds,
            ssl_context=ssl_context,
            transport=transport,
        )
        self._tenant = tenant_id
        self._organization = organization
        self._scopes = frozenset(scopes)
        self._timeout = timeout_seconds

    def tool_adapter(self) -> QueryTracesAdapter:
        return QueryTracesAdapter(self, tenant_id=self._tenant)

    async def query_range(self, query: TraceQuery) -> TraceBackendResult:
        if (query.service, query.environment) not in self._scopes:
            raise InvalidDomainValueError("Tempo query is outside the deployment scope")
        start, end = _window(query)
        time_params = {
            "start": str((start - _EPOCH) // _SECOND),
            "end": str(-((_EPOCH - end) // _SECOND)),
        }
        filters = {
            "resource.service.name": query.service,
            "resource.deployment.environment": query.environment,
            "resource.agentops.tenant": self._tenant.value,
        }
        traceql = " && ".join(f"{key} = {json.dumps(value)}" for key, value in filters.items())
        status = (
            "" if query.status is TraceStatusFilter.ANY else f" && status = {query.status.lower()}"
        )
        params = {
            **time_params,
            "q": "{" + traceql + status + "}",
            "limit": str(query.max_traces + 1),
        }
        try:
            async with asyncio.timeout(self._timeout):
                body = await self._search.read(params, organization=self._organization)
                ids, complete = _search_ids(body, query.max_traces)
                spans: list[TraceBackendSpan] = []
                dropped = 0
                for trace_id in ids:
                    body = await self._details.read(
                        time_params, organization=self._organization, object_id=trace_id
                    )
                    trace, partial = _trace_spans(body, trace_id, query, self._tenant, self._scopes)
                    within_window = all(
                        start <= span.started_at <= span.ended_at <= end for span in trace
                    )
                    if (
                        partial
                        or not within_window
                        or len(spans) + len(trace) > MAX_TRACE_QUERY_SPANS
                    ):
                        complete = False
                        dropped += len(trace)
                    else:
                        spans.extend(trace)
                spans.sort(key=lambda span: (span.trace_id, span.started_at, span.span_id))
                return TraceBackendResult(tuple(spans), complete, dropped)
        except TimeoutError:
            raise TempoQueryFailure("TEMPO_TIMEOUT") from None
        except TelemetryReadError as exc:
            raise TempoQueryFailure(f"TEMPO_{exc}") from None


def _window(query: TraceQuery) -> tuple[datetime, datetime]:
    try:
        start = as_utc(datetime.fromisoformat(query.start))
        end = as_utc(datetime.fromisoformat(query.end))
        if (
            start < _EPOCH + _SECOND
            or end > _EPOCH + timedelta(seconds=2**32 - 1)
            or not timedelta(0) < end - start <= MAX_TRACE_QUERY_WINDOW
            or not isinstance(query.status, TraceStatusFilter)
            or type(query.max_traces) is not int
            or not 1 <= query.max_traces <= MAX_TRACE_QUERY_TRACES
        ):
            raise ValueError
        return start, end
    except (ValueError, TypeError, OverflowError):
        raise InvalidDomainValueError("Tempo query time or trace budget is invalid") from None


def _search_ids(body: bytes, limit: int) -> tuple[tuple[str, ...], bool]:
    try:
        document = json.loads(body, object_pairs_hook=unique_json_object)
        if not isinstance(document, dict):
            raise ValueError
        items = document.get("traces", [])
        metrics = document.get("metrics", {})
        if not isinstance(items, list) or len(items) > limit + 1 or not isinstance(metrics, dict):
            raise ValueError
        ids = []
        for item in items:
            value = item["traceID"]
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{1,32}", value):
                raise ValueError
            if int(value, 16) == 0:
                raise ValueError
            ids.append(value.lower().zfill(32))
        if len(set(ids)) != len(ids):
            raise ValueError
        total = metrics.get("totalJobs", 0)
        completed = metrics.get("completedJobs", 0)
        if type(total) is not int or type(completed) is not int or not 0 <= completed <= total:
            raise ValueError
        return tuple(sorted(ids)[:limit]), len(ids) <= limit and total == completed
    except (ValueError, KeyError, TypeError, RecursionError):
        raise TempoQueryFailure("TEMPO_INVALID_SEARCH") from None


def _trace_spans(
    body: bytes,
    trace_id: str,
    query: TraceQuery,
    tenant: TenantId,
    scopes: frozenset[tuple[str, str]],
) -> tuple[list[TraceBackendSpan], bool]:
    try:
        document = json.loads(body, object_pairs_hook=unique_json_object)
        status = document.get("status", "COMPLETE")
        if status not in ("COMPLETE", "PARTIAL", 0, 1) or isinstance(status, bool):
            raise ValueError
        batches = document["trace"].get("resourceSpans", document["trace"].get("batches", []))
        if not isinstance(batches, list):
            raise ValueError
        spans: list[TraceBackendSpan] = []
        for batch in batches:
            attributes = _resource_scope(batch["resource"]["attributes"])
            service = attributes["service.name"]
            environment = attributes["deployment.environment"]
            if (
                attributes["agentops.tenant"] != tenant.value
                or environment != query.environment
                or (service, environment) not in scopes
            ):
                raise ValueError
            for scope in batch["scopeSpans"]:
                for encoded in scope["spans"]:
                    spans.append(_span(encoded, trace_id, service, environment))
        partial = status in ("PARTIAL", 1)
        if not partial and (
            query.service not in {span.service for span in spans}
            or (
                query.status is not TraceStatusFilter.ANY
                and not any(
                    span.service == query.service and span.status.value == query.status.value
                    for span in spans
                )
            )
        ):
            raise ValueError
        return spans, partial
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
        raise TempoQueryFailure("TEMPO_INVALID_TRACE") from None


def _resource_scope(attributes: Any) -> dict[str, str]:
    selected: dict[str, str] = {}
    for item in attributes:
        key = item["key"]
        if key in _SCOPE_ATTRIBUTES:
            value = item["value"]["stringValue"]
            if key in selected or not isinstance(value, str):
                raise ValueError
            selected[key] = value
    return selected


def _span(encoded: Any, trace_id: str, service: str, environment: str) -> TraceBackendSpan:
    if _wire_id(encoded["traceId"], 16) != trace_id:
        raise ValueError
    parent = encoded.get("parentSpanId")
    status = encoded.get("status", {}).get("code", 0)
    start = _wire_nanos(encoded["startTimeUnixNano"])
    end = _wire_nanos(encoded["endTimeUnixNano"])
    if type(status) not in (int, str) or end < start:
        raise ValueError
    return TraceBackendSpan(
        trace_id=trace_id,
        span_id=_wire_id(encoded["spanId"], 8),
        parent_span_id=_wire_id(parent, 8) if parent else None,
        service=service,
        environment=environment,
        operation=encoded["name"],
        started_at=_EPOCH + timedelta(microseconds=start // 1000),
        ended_at=_EPOCH + timedelta(microseconds=(end + 999) // 1000),
        status=_STATUS[status],
    )


def _wire_id(value: object, size: int) -> str:
    if not isinstance(value, str) or len(value) > size * 2:
        raise ValueError
    if len(value) == size * 2 and re.fullmatch(r"[0-9A-Fa-f]+", value):
        raw = bytes.fromhex(value)
    else:
        raw = base64.b64decode(value, validate=True)
    if len(raw) != size or not any(raw):
        raise ValueError
    return raw.hex()


def _wire_nanos(value: object) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,20}", value):
        raise ValueError
    return int(value)
