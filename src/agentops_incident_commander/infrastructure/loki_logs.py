"""Deployment-bound Loki range reads for the versioned logs tool."""

from __future__ import annotations

import json
import re
import ssl
from datetime import UTC, datetime, timedelta

import httpx
from pydantic import SecretStr

from agentops_incident_commander.domain import InvalidDomainValueError, TenantId, as_utc

from .telemetry_http import TelemetryReadEndpoint, TelemetryReadError, unique_json_object
from .tool_adapters import (
    MAX_LOG_QUERY_RECORDS,
    MAX_LOG_QUERY_WINDOW,
    LogBackendRecord,
    LogBackendResult,
    LogQuery,
    LogSeverity,
    QueryLogsAdapter,
)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
_SEVERITIES = tuple(LogSeverity)
_SERVICE = re.compile(r"[a-z][a-z0-9-]{0,127}")
_ORGANIZATION = re.compile(r"[a-zA-Z0-9_-]{1,150}")


class LokiQueryFailure(RuntimeError):
    """A fixed provider failure without remote labels, endpoints, or payloads."""


class LokiLogBackend:
    def __init__(
        self,
        origin: str,
        tenant_id: TenantId,
        organization: str,
        *,
        scopes: frozenset[tuple[str, str]],
        bearer_token: SecretStr | None = None,
        timeout_seconds: float = 3,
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
            raise InvalidDomainValueError("Loki deployment scope is invalid")
        self._endpoint = TelemetryReadEndpoint(
            origin,
            "/loki/api/v1/query_range",
            max_reply_bytes=4 * 1024 * 1024,
            bearer_token=bearer_token,
            timeout_seconds=timeout_seconds,
            ssl_context=ssl_context,
            transport=transport,
        )
        self._tenant = tenant_id
        self._organization = organization
        self._scopes = frozenset(scopes)

    def tool_adapter(self) -> QueryLogsAdapter:
        return QueryLogsAdapter(self, tenant_id=self._tenant)

    async def query_range(self, query: LogQuery) -> LogBackendResult:
        if (query.service, query.environment) not in self._scopes:
            raise InvalidDomainValueError("Loki query is outside the deployment scope")
        start, end = _query_bounds(query)
        labels = {
            "environment": query.environment,
            "service": query.service,
            "tenant": self._tenant.value,
        }
        allowed = _SEVERITIES[_SEVERITIES.index(query.minimum_severity) :]
        selectors = ",".join(f"{key}={json.dumps(value)}" for key, value in labels.items())
        severity_pattern = "|".join(allowed)
        literal = json.dumps(query.contains, ensure_ascii=False)
        params = {
            "query": f'{{{selectors},severity=~"{severity_pattern}"}} |= {literal}',
            "start": str(start),
            "end": str(end),
            "limit": str(query.limit + 1),
            "direction": "forward",
        }
        try:
            body = await self._endpoint.read(params, organization=self._organization)
        except TelemetryReadError as exc:
            raise LokiQueryFailure(f"LOKI_{exc}") from None
        return _decode(body, query, labels, allowed, start=start, end=end)


def _query_bounds(query: LogQuery) -> tuple[int, int]:
    try:
        start = as_utc(datetime.fromisoformat(query.start))
        end = as_utc(datetime.fromisoformat(query.end))
        if (
            start < _EPOCH
            or not timedelta(0) < end - start <= MAX_LOG_QUERY_WINDOW
            or not isinstance(query.minimum_severity, LogSeverity)
            or type(query.limit) is not int
            or not 1 <= query.limit <= MAX_LOG_QUERY_RECORDS
            or not query.contains.strip()
            or len(query.contains) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in query.contains)
        ):
            raise ValueError
        start_ns = ((start - _EPOCH) // _MICROSECOND) * 1000
        end_ns = ((end - _EPOCH) // _MICROSECOND) * 1000
        if end_ns > 2**63 - 1:
            raise ValueError
        return start_ns, end_ns
    except (ValueError, TypeError, AttributeError):
        raise InvalidDomainValueError(
            "Loki query time, filter or record budget is invalid"
        ) from None


def _decode(
    body: bytes,
    query: LogQuery,
    scope: dict[str, str],
    allowed: tuple[LogSeverity, ...],
    *,
    start: int,
    end: int,
) -> LogBackendResult:
    try:
        envelope = json.loads(body, object_pairs_hook=unique_json_object)
        data = envelope["data"]
        streams = data["result"]
        if (
            envelope["status"] != "success"
            or data["resultType"] != "streams"
            or not isinstance(streams, list)
            or len(streams) > query.limit + 1
        ):
            raise ValueError
        records: list[tuple[int, LogBackendRecord]] = []
        public_labels = tuple((key, scope[key]) for key in ("environment", "service"))
        for stream in streams:
            labels = stream["stream"]
            severity = LogSeverity(labels["severity"])
            if severity not in allowed or any(
                labels.get(key) != value for key, value in scope.items()
            ):
                raise ValueError
            values = stream["values"]
            if not isinstance(values, list) or len(values) + len(records) > query.limit + 1:
                raise ValueError
            for value in values:
                timestamp, message = _entry(value, query.contains, start, end)
                records.append(
                    (
                        timestamp,
                        LogBackendRecord(
                            _EPOCH + timedelta(microseconds=timestamp // 1000),
                            severity,
                            message,
                            public_labels,
                        ),
                    )
                )
        records.sort(key=lambda entry: entry[0])
        overflow = max(0, len(records) - query.limit)
        return LogBackendResult(
            tuple(record for _, record in records[: query.limit]),
            not (overflow or envelope.get("warnings")),
            overflow,
        )
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise LokiQueryFailure("LOKI_INVALID_STREAMS") from None


def _entry(value: object, literal: str, start: int, end: int) -> tuple[int, str]:
    if not isinstance(value, list) or len(value) not in (2, 3):
        raise ValueError
    encoded, message = value[:2]
    if (
        not isinstance(encoded, str)
        or not re.fullmatch(r"[0-9]{1,19}", encoded)
        or not isinstance(message, str)
        or literal not in message
        or (len(value) == 3 and not isinstance(value[2], dict))
    ):
        raise ValueError
    timestamp = int(encoded)
    if not start <= timestamp < end:
        raise ValueError
    return timestamp, message
