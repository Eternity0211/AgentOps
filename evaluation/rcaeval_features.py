"""Label-free bounded telemetry features for RCAEval service localization."""

from __future__ import annotations

import math
from collections import Counter
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from evaluation.rcaeval_contract import (
    Modality,
    ReadOnlyTelemetryAdapter,
    TelemetryQuery,
    TelemetryResult,
)


class FeatureArm(StrEnum):
    BASELINE = "BASELINE"
    CANDIDATE = "CANDIDATE"


class StrictFeatureModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ServiceFeature(StrictFeatureModel):
    service: str
    metric_after_anomaly_score: float | None
    metric_change_anomaly_score: float | None
    log_after_count: int = Field(ge=0)
    log_delta: int | None
    trace_after_count: int = Field(ge=0)
    trace_delta: int | None
    error_after_count: int = Field(ge=0)
    error_delta: int | None
    duration_after_mean: float | None
    duration_delta: float | None


class TelemetryCoverageAudit(StrictFeatureModel):
    modality: Modality
    source_rows: int = Field(ge=0)
    represented_rows: int = Field(ge=0)
    excluded_rows: int = Field(ge=0)
    time_bucket_count: int = Field(ge=1, le=200)
    populated_time_buckets: int = Field(ge=0, le=200)
    missing_time_buckets: int = Field(ge=0, le=200)
    coverage_ratio: float = Field(ge=0, le=1, allow_inf_nan=False)
    truncated: bool


class LocalizationContext(StrictFeatureModel):
    schema_version: str = "rcaeval-localization-context/2.0.0"
    case_id: str
    arm: FeatureArm
    candidate_services: tuple[str, ...]
    features: tuple[ServiceFeature, ...]
    missing_modalities: tuple[Modality, ...]
    coverage_audits: tuple[TelemetryCoverageAudit, ...]
    truncated_queries: int = Field(ge=0)
    tool_calls: int = Field(ge=0, le=24)


def _normalized(value: object) -> str:
    return "".join(character for character in str(value).lower() if character.isalnum())


def _service_for(value: object, candidates: tuple[str, ...]) -> str | None:
    normalized = _normalized(value)
    matches = [item for item in candidates if _normalized(item) in normalized]
    return max(matches, key=len) if matches else None


def _mean(values: list[float]) -> float | None:
    finite = [value for value in values if math.isfinite(value)]
    return None if not finite else sum(finite) / len(finite)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _difference(after: float | None, before: float | None) -> float | None:
    return None if after is None or before is None else after - before


def _select_metric_columns(columns: tuple[str, ...], service: str) -> tuple[str, ...]:
    priority = ("error", "latency", "duration", "cpu", "memory", "network", "request")
    candidates = [
        column
        for column in columns
        if column != "time" and _normalized(service) in _normalized(column)
    ]
    return tuple(
        sorted(
            candidates,
            key=lambda column: (
                next(
                    (index for index, token in enumerate(priority) if token in column.lower()),
                    len(priority),
                ),
                column,
            ),
        )[:6]
    )


def _query(
    adapter: ReadOnlyTelemetryAdapter,
    modality: Modality,
    columns: tuple[str, ...],
    start: int,
    end: int,
) -> TelemetryResult | None:
    if not columns or end < start:
        return None
    return adapter.query(
        TelemetryQuery(
            modality=modality,
            columns=columns,
            start_unix_s=start,
            end_unix_s=end,
            limit=200,
        )
    )


def _metric_means(result: TelemetryResult | None, columns: tuple[str, ...]) -> dict[str, float]:
    if result is None:
        return {}
    means = {}
    for column in columns:
        total = weight = 0.0
        for row in result.rows:
            number = _number(row.get(column))
            count = _number(row.get(f"__value_count__{column}"))
            if number is not None and count is not None and count > 0:
                total += number * count
                weight += count
        if weight:
            means[column] = total / weight
    return means


def _metric_key(column: str, service: str) -> str:
    key = _normalized(column).replace(_normalized(service), "", 1)
    return key or _normalized(column)


def _lower_is_worse(metric_key: str) -> bool:
    return any(token in metric_key for token in ("available", "free", "idle", "success", "healthy"))


def _standardized_metric(values: dict[str, float], *, lower_is_worse: bool) -> dict[str, float]:
    """Return population-z anomaly scores; missing values are omitted and ties stay tied."""
    if not values:
        return {}
    center = sum(values.values()) / len(values)
    variance = sum((value - center) ** 2 for value in values.values()) / len(values)
    if variance == 0.0:
        return {service: 0.0 for service in values}
    scale = math.sqrt(variance)
    direction = -1.0 if lower_is_worse else 1.0
    return {service: direction * (value - center) / scale for service, value in values.items()}


def _aggregate_metric_scores(
    raw: dict[str, dict[str, float]], candidates: tuple[str, ...]
) -> dict[str, float | None]:
    by_metric: dict[str, dict[str, float]] = {}
    for service, metrics in raw.items():
        for key, value in metrics.items():
            by_metric.setdefault(key, {})[service] = value
    scores: dict[str, list[float]] = {service: [] for service in candidates}
    for key, values in sorted(by_metric.items()):
        for service, score in _standardized_metric(
            values, lower_is_worse=_lower_is_worse(key)
        ).items():
            scores[service].append(score)
    return {service: _mean(values) for service, values in scores.items()}


def _row_counts(
    result: TelemetryResult | None,
    service_column: str,
    candidates: tuple[str, ...],
) -> Counter[str]:
    counts: Counter[str] = Counter()
    if result is not None:
        for row in result.rows:
            service = _service_for(row.get(service_column, ""), candidates)
            if service is not None:
                counts[service] += int(row.get("__row_count", 1))
    return counts


def _trace_stats(
    result: TelemetryResult | None,
    candidates: tuple[str, ...],
    *,
    duration_column: str | None,
    status_column: str | None,
) -> tuple[Counter[str], Counter[str], dict[str, float | None]]:
    counts: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    durations: dict[str, list[tuple[float, int]]] = {service: [] for service in candidates}
    if result is not None:
        for row in result.rows:
            service = _service_for(row.get("serviceName", ""), candidates)
            if service is None:
                continue
            row_count = int(row.get("__row_count", 1))
            counts[service] += row_count
            if status_column is not None:
                status = str(row.get(status_column, "")).lower()
                if "error" in status or status in {"2", "500", "503"}:
                    errors[service] += row_count
            if duration_column is not None:
                duration = _number(row.get(duration_column))
                if duration is not None:
                    duration_count = int(row.get(f"__value_count__{duration_column}", row_count))
                    durations[service].append((duration, duration_count))
    return (
        counts,
        errors,
        {
            service: (
                None
                if not values or sum(weight for _, weight in values) == 0
                else sum(value * weight for value, weight in values)
                / sum(weight for _, weight in values)
            )
            for service, values in durations.items()
        },
    )


def build_localization_context(task_dir: Path, arm: FeatureArm) -> LocalizationContext:
    """Build bounded aggregate features; evaluator answers are never accepted or read."""
    adapter = ReadOnlyTelemetryAdapter(task_dir)
    task = adapter.task
    before = (task.observation_start_unix_s, task.analysis_split_unix_s - 1)
    after = (task.analysis_split_unix_s, task.observation_end_unix_s)
    queries: list[TelemetryResult] = []
    metric_after_raw: dict[str, dict[str, float]] = {}
    metric_change_raw: dict[str, dict[str, float]] = {}
    metric_schema = adapter.columns(Modality.METRICS)
    for service in task.candidate_services:
        columns = _select_metric_columns(metric_schema, service)
        before_result = _query(adapter, Modality.METRICS, columns, *before)
        after_result = _query(adapter, Modality.METRICS, columns, *after)
        queries.extend(item for item in (before_result, after_result) if item is not None)
        before_means = _metric_means(before_result, columns)
        after_means = _metric_means(after_result, columns)
        metric_after_raw[service] = {
            _metric_key(column, service): value for column, value in after_means.items()
        }
        metric_change_raw[service] = {
            _metric_key(column, service): after_means[column] - before
            for column, before in before_means.items()
            if column in after_means
        }

    metric_after_scores = _aggregate_metric_scores(metric_after_raw, task.candidate_services)
    metric_change_scores = _aggregate_metric_scores(metric_change_raw, task.candidate_services)

    log_before = log_after = None
    log_columns = adapter.columns(Modality.LOGS)
    if log_columns:
        service_column = "container_name" if "container_name" in log_columns else "serviceName"
        log_selected = (service_column,)
        log_before = _query(adapter, Modality.LOGS, log_selected, *before)
        log_after = _query(adapter, Modality.LOGS, log_selected, *after)
        queries.extend(item for item in (log_before, log_after) if item is not None)
        log_before_counts = _row_counts(log_before, service_column, task.candidate_services)
        log_after_counts = _row_counts(log_after, service_column, task.candidate_services)
    else:
        log_before_counts = Counter()
        log_after_counts = Counter()

    trace_before = trace_after = None
    trace_columns = adapter.columns(Modality.TRACES)
    duration_column = next(
        (name for name in ("duration", "durationMillis") if name in trace_columns), None
    )
    status_column = next((name for name in ("statusCode", "status") if name in trace_columns), None)
    if trace_columns and "serviceName" in trace_columns:
        trace_selected = tuple(
            name for name in ("serviceName", duration_column, status_column) if name is not None
        )
        trace_before = _query(adapter, Modality.TRACES, trace_selected, *before)
        trace_after = _query(adapter, Modality.TRACES, trace_selected, *after)
        queries.extend(item for item in (trace_before, trace_after) if item is not None)
    before_counts, before_errors, before_durations = _trace_stats(
        trace_before,
        task.candidate_services,
        duration_column=duration_column,
        status_column=status_column,
    )
    after_counts, after_errors, after_durations = _trace_stats(
        trace_after,
        task.candidate_services,
        duration_column=duration_column,
        status_column=status_column,
    )
    include_delta = arm is FeatureArm.CANDIDATE
    features = []
    for service in task.candidate_services:
        features.append(
            ServiceFeature(
                service=service,
                metric_after_anomaly_score=metric_after_scores[service],
                metric_change_anomaly_score=(
                    metric_change_scores[service] if include_delta else None
                ),
                log_after_count=log_after_counts[service],
                log_delta=(log_after_counts[service] - log_before_counts[service])
                if include_delta
                else None,
                trace_after_count=after_counts[service],
                trace_delta=(after_counts[service] - before_counts[service])
                if include_delta
                else None,
                error_after_count=after_errors[service],
                error_delta=(after_errors[service] - before_errors[service])
                if include_delta
                else None,
                duration_after_mean=after_durations[service],
                duration_delta=_difference(after_durations[service], before_durations[service])
                if include_delta
                else None,
            )
        )
    available = {item.modality for item in task.files if item.available}
    return LocalizationContext(
        case_id=task.case_id,
        arm=arm,
        candidate_services=task.candidate_services,
        features=tuple(features),
        missing_modalities=tuple(item for item in Modality if item not in available),
        coverage_audits=tuple(
            TelemetryCoverageAudit(
                modality=item.modality,
                source_rows=item.source_rows,
                represented_rows=item.represented_rows,
                excluded_rows=item.excluded_rows,
                time_bucket_count=item.time_bucket_count,
                populated_time_buckets=item.populated_time_buckets,
                missing_time_buckets=item.missing_time_buckets,
                coverage_ratio=item.coverage_ratio,
                truncated=item.truncated,
            )
            for item in queries
        ),
        truncated_queries=sum(item.truncated for item in queries),
        tool_calls=len(queries),
    )
