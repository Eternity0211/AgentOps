"""FC4h offline development check for normalized memory and impact artifacts."""

from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import pairwise
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agentops_incident_commander.application.evidence_gate import (
    EvidenceReader,
    evaluate_evidence_gate,
    resolve_gate_evidence_references,
)
from agentops_incident_commander.domain import (
    Artifact,
    ArtifactContent,
    ArtifactId,
    ArtifactStorage,
    Evidence,
    EvidenceGateDecision,
    EvidenceGateOutcome,
    EvidenceGateRules,
    EvidenceSourceType,
    IncidentId,
    Principal,
    PromptInjectionStatus,
    RootCauseEvidenceClaim,
    TenantId,
    TrustClassification,
)
from evaluation.memory_evidence import GcPhase, MemoryPattern, MemorySample, assess_memory_series
from evaluation.recall_telemetry import nanos, request_errors, trace_samples


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Reading(_Record):
    unix_second: int = Field(ge=0)
    retained_bytes: int
    allocations: int
    releases: int
    cycle: int | None = Field(default=None, ge=0)
    phase: GcPhase | None = None


class Retention(_Record):
    schema_id: Literal["retention.v1"]
    service: str
    limit_bytes: int = Field(gt=0)
    readings: tuple[Reading, ...] = Field(min_length=5, max_length=256)


class Impact(_Record):
    schema_id: Literal["request-errors.v1"]
    service: str
    unix_second: int = Field(ge=0)
    failed_requests: int = Field(gt=0)


@dataclass
class _Capture:
    """Keep the exact bytes retrieved by the resolver for this decision only."""

    storage: ArtifactStorage
    payloads: dict[ArtifactId, bytes] = field(default_factory=dict)

    def store(self, artifact: Artifact, content: bytes) -> Artifact:
        raise AssertionError("read-only evaluation")

    def retrieve(
        self,
        artifact_id: ArtifactId,
        *,
        incident_id: IncidentId,
        principal: Principal | None,
        at: datetime,
    ) -> ArtifactContent:
        result = self.storage.retrieve(
            artifact_id, incident_id=incident_id, principal=principal, at=at
        )
        self.payloads[artifact_id] = result.content
        return result


def _supports(trace: Evidence, metric: Evidence, capture: _Capture, service: str) -> bool:
    for item in (trace, metric):
        if (
            item.trust != TrustClassification.DIRECT_OBSERVATION
            or item.prompt_injection_status != PromptInjectionStatus.NONE
        ):
            return False
    if "request_spec_encoding" in trace.normalized_query.as_dict():
        samples = trace_samples(trace, capture.payloads[trace.artifact_id], service)
        return request_errors(
            metric, capture.payloads[metric.artifact_id], service
        ) and chronological(samples, nanos(metric.observed_from), nanos(metric.observed_to))
    if any(e.normalized_query.as_dict().get("service") != service for e in (trace, metric)):
        return False
    series = Retention.model_validate_json(capture.payloads[trace.artifact_id])
    impact = Impact.model_validate_json(capture.payloads[metric.artifact_id])
    rows = series.readings
    if not (
        series.service == service == impact.service
        and trace.observed_from.timestamp() <= rows[0].unix_second
        and rows[-1].unix_second <= trace.observed_to.timestamp()
        and metric.observed_from.timestamp() <= impact.unix_second <= metric.observed_to.timestamp()
    ):
        return False
    samples = tuple(
        MemorySample(
            row.unix_second * 10**9,
            row.retained_bytes,
            row.allocations,
            row.releases,
            series.limit_bytes,
            (trace.id.value,),
            row.cycle,
            row.phase,
        )
        for row in rows
    )
    return chronological(samples, impact.unix_second * 10**9, impact.unix_second * 10**9)


def chronological(rows: tuple[MemorySample, ...], start: int, end: int) -> bool:
    if (
        rows[0].gc_phase is not None
        or rows[-1].gc_phase is not None
        or any(
            a.observed_at_unix_nano >= b.observed_at_unix_nano
            or a.allocation_count > b.allocation_count
            or a.release_count > b.release_count
            for a, b in pairwise(rows)
        )
    ):
        return False
    pending = None
    previous = -1
    after = None
    for row in rows:
        if row.gc_phase is GcPhase.BEFORE:
            if (
                pending is not None
                or row.gc_cycle is None
                or row.gc_cycle <= previous
                or row.retained_bytes <= rows[0].retained_bytes
            ):
                return False
            pending = row.gc_cycle
        elif row.gc_phase is GcPhase.AFTER:
            if pending is None or row.gc_cycle != pending:
                return False
            previous, pending = pending, None
            after = row
    return (
        pending is None
        and after is not None
        and after.observed_at_unix_nano < start <= end <= rows[-1].observed_at_unix_nano
        and rows[-1].retained_bytes > after.retained_bytes
        and assess_memory_series(rows).pattern is MemoryPattern.SUSTAINED_RETENTION
    )


async def evaluate_memory_claim(
    claim: RootCauseEvidenceClaim,
    *,
    service: str,
    tenant_id: TenantId,
    principal: Principal,
    reader: EvidenceReader,
    storage: ArtifactStorage,
    at: datetime,
) -> EvidenceGateDecision:
    """Require one trace and one independent impact metric for this development arm."""
    capture = _Capture(storage)
    resolution = await resolve_gate_evidence_references(
        claim,
        tenant_id=tenant_id,
        principal=principal,
        reader=reader,
        artifact_storage=capture,
        at=at,
    )
    rules = EvidenceGateRules()
    decision = evaluate_evidence_gate(claim, resolution, rules=rules, at=at)
    if decision.outcome != EvidenceGateOutcome.PASS:
        return decision
    sources = {
        e.source_type: e
        for e in resolution.verified_evidence
        if e.id in claim.supporting_evidence_ids
    }
    if len(claim.supporting_evidence_ids) == 2 and set(sources) == {
        EvidenceSourceType.TRACE,
        EvidenceSourceType.METRIC,
    }:
        try:
            if _supports(
                sources[EvidenceSourceType.TRACE],
                sources[EvidenceSourceType.METRIC],
                capture,
                service,
            ):
                return decision
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            pass  # Invalid normalized telemetry is a material gap.
    incomplete = replace(
        claim, missing_evidence=("Complete retention and post-GC impact required",)
    )
    return evaluate_evidence_gate(incomplete, resolution, rules=rules, at=at)
