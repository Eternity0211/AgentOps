"""Closed, versioned projections of immutable Evidence for production model input."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from agentops_incident_commander.domain import (
    NORMALIZED_PAYLOAD_SCHEMA_VERSION,
    ArtifactContent,
    Evidence,
    EvidenceSourceType,
    EvidenceValidationStatus,
    InvalidDomainValueError,
    RedactionStatus,
    as_utc,
    validate_evidence_content,
)

from .tool_adapters import LogSeverity, MetricName, TopologyRelation, TraceStatus

MAX_PRODUCTION_EVIDENCE_BYTES = 512 * 1024
_MAX_ROWS = 4096
_MILLISECOND = timedelta(milliseconds=1)
PRODUCTION_EVIDENCE_SOURCES = {
    EvidenceSourceType.METRIC: ("query_metrics", "prometheus"),
    EvidenceSourceType.LOG: ("query_logs", "loki"),
    EvidenceSourceType.TRACE: ("query_traces", "tempo"),
    EvidenceSourceType.DEPLOYMENT: ("query_deployments", "deployment-registry"),
    EvidenceSourceType.TOPOLOGY: ("get_service_topology", "service-catalog"),
}


def _unique_object(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate JSON member")
    return result


def _rows(payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = payload[key]
    if not isinstance(value, list) or len(value) > _MAX_ROWS:
        raise ValueError("invalid observation rows")
    if any(not isinstance(row, dict) for row in value):
        raise ValueError("invalid observation row")
    return value


def _timestamp(value: object, evidence: Evidence) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid observation timestamp")
    result = as_utc(datetime.fromisoformat(value))
    if not evidence.observed_from <= result <= evidence.observed_to:
        raise ValueError("observation outside Evidence window")
    return result


def _metric(payload: dict[str, Any], evidence: Evidence) -> dict[str, object]:
    metric = MetricName(payload["query"]["metric"])
    points = []
    previous = None
    for row in _rows(payload, "samples"):
        observed = _timestamp(row["observed_at"], evidence)
        if previous is not None and observed <= previous:
            raise ValueError("metric samples are not strictly ordered")
        previous = observed
        value = row["value"]
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError("invalid observation number")
        points.append(value)
    return {
        "metric": metric.value,
        "count": len(points),
        "first": points[0] if points else None,
        "last": points[-1] if points else None,
        "minimum": min(points, default=None),
        "maximum": max(points, default=None),
    }


def _counts(rows: list[dict[str, Any]], field: str, allowed: type[StrEnum]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = allowed(row[field]).value
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _project(payload: dict[str, Any], evidence: Evidence) -> dict[str, object]:
    match evidence.source_type:
        case EvidenceSourceType.METRIC:
            return _metric(payload, evidence)
        case EvidenceSourceType.LOG:
            logs = _rows(payload, "records")
            for row in logs:
                _timestamp(row["observed_at"], evidence)
            return {"severity_counts": _counts(logs, "severity", LogSeverity)}
        case EvidenceSourceType.TRACE:
            spans = _rows(payload, "spans")
            durations = []
            for span in spans:
                start = _timestamp(span["started_at"], evidence)
                end = _timestamp(span["ended_at"], evidence)
                if end < start:
                    raise ValueError("trace span is reversed")
                durations.append((end - start) // _MILLISECOND)
            return {
                "span_counts": _counts(spans, "status", TraceStatus),
                "longest_span_ms": max(durations, default=None),
            }
        case EvidenceSourceType.DEPLOYMENT:
            times = [_timestamp(row["occurred_at"], evidence) for row in _rows(payload, "records")]
            return {
                "deployment_count": len(times),
                "latest_change": max(times).isoformat() if times else None,
            }
        case EvidenceSourceType.TOPOLOGY:
            return {
                "node_count": len(_rows(payload, "nodes")),
                "edge_counts": _counts(_rows(payload, "edges"), "relation", TopologyRelation),
            }


def summarize_evidence_artifact(
    evidence: Evidence, artifact_content: ArtifactContent, *, now: datetime
) -> dict[str, object]:
    artifact = artifact_content.artifact
    if (
        len(artifact_content.content) > MAX_PRODUCTION_EVIDENCE_BYTES
        or artifact.media_type != "application/json"
        or artifact.content_schema_version != NORMALIZED_PAYLOAD_SCHEMA_VERSION
        or (
            evidence.source_type in (EvidenceSourceType.LOG, EvidenceSourceType.TRACE)
            and (
                artifact.redaction_status is not RedactionStatus.REDACTED
                or evidence.lineage.redaction_transform_id is None
            )
        )
    ):
        raise InvalidDomainValueError("Diagnosis Artifact is ineligible for context")
    verification = validate_evidence_content(evidence, artifact_content, at=now)
    if verification.status is not EvidenceValidationStatus.VALID:
        raise InvalidDomainValueError("Diagnosis Artifact is unavailable in the current scope")

    try:
        payload = json.loads(artifact_content.content, object_pairs_hook=_unique_object)
        tool, source = PRODUCTION_EVIDENCE_SOURCES[evidence.source_type]
        if (
            not isinstance(payload, dict)
            or evidence.tool_name != tool
            or evidence.tool_version != "1.0.0"
            or evidence.tool_schema_version != "1.0.0"
            or payload.get("schema_version") != "1.0.0"
            or payload.get("source") != source
        ):
            raise ValueError("invalid observation envelope")
        summary = _project(payload, evidence)
        if evidence.source_type is not EvidenceSourceType.TOPOLOGY:
            complete = payload["complete_window"]
            dropped = payload["records_dropped"]
            if (
                type(complete) is not bool
                or type(dropped) is not int
                or not 0 <= dropped <= 100_000_000
            ):
                raise ValueError("invalid observation coverage")
            summary.update(complete_window=complete, records_dropped=dropped)
        return summary
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise InvalidDomainValueError(
            "Diagnosis Artifact has an unsupported observation schema"
        ) from None
