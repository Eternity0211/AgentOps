"""Deployment-bound, read-only Prometheus range queries for the metrics tool."""

from __future__ import annotations

import json
import math
import re
import ssl
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
from pydantic import SecretStr

from agentops_incident_commander.domain import InvalidDomainValueError, TenantId, as_utc

from .collectors import MAX_COLLECTOR_RECORDS, MetricSample
from .telemetry_http import TelemetryReadEndpoint, TelemetryReadError, unique_json_object
from .tool_adapters import (
    MAX_METRIC_QUERY_WINDOW,
    MetricBackendResult,
    MetricName,
    MetricQuery,
    QueryMetricsAdapter,
)

_SERVICE = re.compile(r"[a-z][a-z0-9-]{0,127}")
_ENVIRONMENTS = {"production", "staging"}
_MAX_REPLY_BYTES = 256 * 1024
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class PrometheusQueryFailure(RuntimeError):
    """A fixed provider failure without remote labels, endpoints, or payloads."""


class PrometheusMetricBackend:
    def __init__(
        self,
        origin: str,
        tenant_id: TenantId,
        *,
        scopes: frozenset[tuple[str, str]],
        bearer_token: SecretStr | None = None,
        timeout_seconds: float = 3,
        ssl_context: ssl.SSLContext | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if (
            not isinstance(tenant_id, TenantId)
            or not 1 <= len(scopes) <= 256
            or any(
                _SERVICE.fullmatch(service) is None or environment not in _ENVIRONMENTS
                for service, environment in scopes
            )
        ):
            raise InvalidDomainValueError("Prometheus deployment scope is invalid")
        self._endpoint = TelemetryReadEndpoint(
            origin,
            "/api/v1/query_range",
            max_reply_bytes=_MAX_REPLY_BYTES,
            bearer_token=bearer_token,
            timeout_seconds=timeout_seconds,
            ssl_context=ssl_context,
            transport=transport,
        )
        self._tenant = tenant_id
        self._scopes = frozenset(scopes)
        self._timeout = timeout_seconds

    def tool_adapter(self) -> QueryMetricsAdapter:
        """Bind the typed Tool Gateway invocation context to this source's tenant."""
        return QueryMetricsAdapter(self, tenant_id=self._tenant)

    async def query_range(self, query: MetricQuery) -> MetricBackendResult:
        if (query.service, query.environment) not in self._scopes or not isinstance(
            query.metric, MetricName
        ):
            raise InvalidDomainValueError("Prometheus query is outside the deployment scope")
        start, end, expected = _window(query)
        labels = {
            "environment": query.environment,
            "service": query.service,
            "tenant": self._tenant.value,
        }
        # Each value is an exact match in a deployment-owned scope; no caller-provided PromQL.
        selectors = ",".join(f"{key}={json.dumps(value)}" for key, value in labels.items())
        params = {
            "query": f"{query.metric.value}{{{selectors}}}",
            "start": start.isoformat(),
            "end": end.isoformat(),
            "step": str(query.step_seconds),
            "timeout": f"{max(1, int(self._timeout * 1000))}ms",
            "limit": "2",
        }
        try:
            body = await self._endpoint.read(params)
        except TelemetryReadError as exc:
            raise PrometheusQueryFailure(f"PROMETHEUS_{exc}") from None
        return _decode(body, query.metric, labels, start, end, query.step_seconds, expected)


def _window(query: MetricQuery) -> tuple[datetime, datetime, int]:
    try:
        start = as_utc(datetime.fromisoformat(query.start))
        end = as_utc(datetime.fromisoformat(query.end))
        step = query.step_seconds
        if (
            type(step) is not int
            or not 1 <= step <= 300
            or not timedelta(0) < end - start <= MAX_METRIC_QUERY_WINDOW
            or start.microsecond % 1000
            or end.microsecond % 1000
        ):
            raise ValueError
        expected = (end - start) // timedelta(seconds=step) + 1
        if expected > MAX_COLLECTOR_RECORDS:
            raise ValueError
        return start, end, expected
    except (ValueError, TypeError, InvalidDomainValueError):
        raise InvalidDomainValueError("Prometheus query time or sample budget is invalid") from None


def _decode(
    body: bytes,
    metric: MetricName,
    labels: dict[str, str],
    start: datetime,
    end: datetime,
    step_seconds: int,
    expected: int,
) -> MetricBackendResult:
    try:
        envelope = json.loads(body, object_pairs_hook=unique_json_object, parse_float=Decimal)
        if envelope["status"] != "success" or envelope["data"]["resultType"] != "matrix":
            raise ValueError
        warnings = envelope.get("warnings", [])
        infos = envelope.get("infos", [])
        series = envelope["data"]["result"]
        if not isinstance(warnings, list) or not isinstance(infos, list):
            raise ValueError
        if not isinstance(series, list) or len(series) > 1:
            raise ValueError
        if not series:
            return MetricBackendResult((), False, expected)
        result = series[0]
        values = result["values"]
        if (
            result["metric"] != {"__name__": metric.value, **labels}
            or result.get("histograms")
            or not isinstance(values, list)
            or len(values) > expected
        ):
            raise ValueError
        samples: list[MetricSample] = []
        step = timedelta(seconds=step_seconds)
        public_labels = tuple((key, labels[key]) for key in ("environment", "service"))
        for pair in values:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError
            timestamp, encoded = pair
            if type(timestamp) not in (int, Decimal) or not isinstance(encoded, str):
                raise ValueError
            if not Decimal(timestamp).is_finite() or abs(Decimal(timestamp)) > 300_000_000_000:
                raise ValueError
            micros = timestamp * 1_000_000
            observed_at = _EPOCH + timedelta(microseconds=int(micros))
            if (
                micros != int(micros)
                or not start <= observed_at <= end
                or (observed_at - start) % step
                or (samples and observed_at <= samples[-1].observed_at)
            ):
                raise ValueError
            value = float(encoded)
            if not math.isfinite(value):
                raise ValueError
            samples.append(MetricSample(metric.value, observed_at, value, public_labels))
        return MetricBackendResult(
            tuple(samples),
            not (warnings or infos) and len(samples) == expected,
            expected - len(samples),
        )
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise PrometheusQueryFailure("PROMETHEUS_INVALID_MATRIX") from None
