"""Verified projections preserve provenance and exclude source text."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from agentops_incident_commander.domain import (
    ArtifactContent,
    ArtifactId,
    ArtifactIntegrityError,
    EvidenceBuildRequest,
    EvidenceId,
    EvidenceLineage,
    EvidenceNormalizer,
    EvidenceSourceType,
    IncidentId,
    InvalidDomainValueError,
    JsonValue,
    NormalizedEvidence,
    NormalizedQuery,
    PromptInjectionStatus,
    QualitySignals,
    QueryParameter,
    RedactionStatus,
    RedactionTransformId,
    TenantId,
    ToolCallId,
    TrustClassification,
    WorkflowRunId,
)
from agentops_incident_commander.infrastructure.production_context import (
    summarize_evidence_artifact,
)

NOW = datetime(2026, 12, 3, 1, tzinfo=UTC)
START = NOW - timedelta(minutes=1)
END = NOW - timedelta(seconds=30)


def _normalized(
    source: EvidenceSourceType, tool: str, payload: dict[str, JsonValue]
) -> NormalizedEvidence:
    return EvidenceNormalizer().normalize(
        EvidenceBuildRequest(
            evidence_id=EvidenceId("evidence-ctx"),
            artifact_id=ArtifactId("artifact-ctx"),
            tenant_id=TenantId("tenant-ctx"),
            incident_id=IncidentId("incident-ctx"),
            source_type=source,
            source_instance="fixture-context",
            tool_name=tool,
            tool_version="1.0.0",
            tool_schema_version="1.0.0",
            normalized_query=NormalizedQuery((QueryParameter("service", "fixture"),)),
            observed_from=START,
            observed_to=END,
            collected_at=NOW,
            expires_at=NOW + timedelta(minutes=5),
            artifact_expires_at=NOW + timedelta(minutes=5),
            parser_version="1.0.0",
            normalizer_version="1.0.0",
            quality_signals=QualitySignals(True, True, 1),
            lineage=EvidenceLineage(
                ToolCallId("call-ctx"),
                WorkflowRunId("run-ctx"),
                RedactionTransformId("redaction-ctx"),
            ),
            trust=TrustClassification.DIRECT_OBSERVATION,
            prompt_injection_status=PromptInjectionStatus.NONE,
            redaction_status=RedactionStatus.REDACTED,
        ),
        {"schema_version": "1.0.0", "complete_window": True, "records_dropped": 1, **payload},
    )


@pytest.mark.parametrize(
    ("kind", "tool", "payload", "expected"),
    [
        (
            EvidenceSourceType.METRIC,
            "query_metrics",
            {
                "source": "prometheus",
                "query": {"metric": "http_request_error_rate", "label": "private fixture"},
                "samples": [
                    {"observed_at": START.isoformat(), "value": 0.1},
                    {"observed_at": END.isoformat(), "value": 0.2},
                ],
            },
            {
                "metric": "http_request_error_rate",
                "count": 2,
                "first": 0.1,
                "last": 0.2,
                "minimum": 0.1,
                "maximum": 0.2,
            },
        ),
        (
            EvidenceSourceType.LOG,
            "query_logs",
            {
                "source": "loki",
                "records": [
                    {
                        "observed_at": START.isoformat(),
                        "severity": "ERROR",
                        "message": "private fixture",
                    }
                ],
            },
            {"severity_counts": {"ERROR": 1}},
        ),
        (
            EvidenceSourceType.TRACE,
            "query_traces",
            {
                "source": "tempo",
                "spans": [
                    {
                        "started_at": START.isoformat(),
                        "ended_at": END.isoformat(),
                        "status": "ERROR",
                        "operation": "private fixture",
                    }
                ],
            },
            {"span_counts": {"ERROR": 1}, "longest_span_ms": 30000},
        ),
        (
            EvidenceSourceType.DEPLOYMENT,
            "query_deployments",
            {
                "source": "deployment-registry",
                "records": [{"occurred_at": END.isoformat(), "version": "private fixture"}],
            },
            {"deployment_count": 1, "latest_change": END.isoformat()},
        ),
        (
            EvidenceSourceType.TOPOLOGY,
            "get_service_topology",
            {
                "source": "service-catalog",
                "nodes": [{}],
                "edges": [{"relation": "CALLS", "source": "private fixture"}],
            },
            {"node_count": 1, "edge_counts": {"CALLS": 1}},
        ),
    ],
)
def test_projection_accepts_only_closed_summary_fields(
    kind: EvidenceSourceType, tool: str, payload: dict[str, JsonValue], expected: dict[str, object]
) -> None:
    item = _normalized(kind, tool, payload)
    actual = summarize_evidence_artifact(
        item.evidence, ArtifactContent(item.artifact, item.content), now=NOW
    )
    if kind is not EvidenceSourceType.TOPOLOGY:
        expected = {**expected, "complete_window": True, "records_dropped": 1}
    assert actual == expected


@pytest.mark.parametrize(
    "body",
    [
        {"source": "private fixture", "records": []},
        {"source": "loki", "records": [{}]},
        {"source": "loki", "records": [{"observed_at": NOW.isoformat(), "severity": "ERROR"}]},
        {
            "source": "loki",
            "records": [{"observed_at": END.isoformat(), "severity": "private fixture"}],
        },
        {"source": "loki", "records": [], "records_dropped": True},
    ],
)
def test_projection_refuses_unsupported_envelopes(body: dict[str, JsonValue]) -> None:
    item = _normalized(EvidenceSourceType.LOG, "query_logs", body)
    with pytest.raises(InvalidDomainValueError, match="unsupported observation schema"):
        summarize_evidence_artifact(
            item.evidence, ArtifactContent(item.artifact, item.content), now=NOW
        )


def test_projection_refuses_unredacted_expired_tampered_and_wrong_owner_artifacts() -> None:
    item = _normalized(EvidenceSourceType.LOG, "query_logs", {"source": "loki", "records": []})
    unredacted = replace(item.artifact, redaction_status=RedactionStatus.NOT_REQUIRED)
    with pytest.raises(InvalidDomainValueError, match="ineligible for context"):
        summarize_evidence_artifact(
            item.evidence, ArtifactContent(unredacted, item.content), now=NOW
        )
    with pytest.raises(InvalidDomainValueError, match="unavailable in the current scope"):
        summarize_evidence_artifact(
            item.evidence,
            ArtifactContent(item.artifact, item.content),
            now=NOW + timedelta(hours=1),
        )
    with pytest.raises(ArtifactIntegrityError):
        summarize_evidence_artifact(
            item.evidence, ArtifactContent(item.artifact, b"modified"), now=NOW
        )
    foreign = replace(item.artifact, tenant_id=TenantId("wrong-tenant"))
    with pytest.raises(ArtifactIntegrityError):
        summarize_evidence_artifact(item.evidence, ArtifactContent(foreign, item.content), now=NOW)
