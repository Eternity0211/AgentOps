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
            item.normalized_query.as_dict().get("service") != service
            or item.trust != TrustClassification.DIRECT_OBSERVATION
            or item.prompt_injection_status != PromptInjectionStatus.NONE
        ):
            return False
    series = Retention.model_validate_json(capture.payloads[trace.artifact_id])
    impact = Impact.model_validate_json(capture.payloads[metric.artifact_id])
    rows = series.readings
    if not (
        series.service == service == impact.service
        and trace.observed_from.timestamp() <= rows[0].unix_second
        and rows[-1].unix_second <= trace.observed_to.timestamp()
        and metric.observed_from.timestamp() <= impact.unix_second <= metric.observed_to.timestamp()
        and rows[0].phase is None
        and rows[-1].phase is None
    ):
        return False
    if any(
        a.unix_second >= b.unix_second or a.allocations > b.allocations or a.releases > b.releases
        for a, b in pairwise(rows)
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
    pending = None
    previous = -1
    after = None
    for row in rows:
        if row.phase is GcPhase.BEFORE:
            if (
                pending is not None
                or row.cycle is None
                or row.cycle <= previous
                or row.retained_bytes <= rows[0].retained_bytes
            ):
                return False
            pending = row.cycle
        elif row.phase is GcPhase.AFTER:
            if pending is None or row.cycle != pending:
                return False
            previous, pending = pending, None
            after = row
    return (
        pending is None
        and after is not None
        and after.unix_second < impact.unix_second <= rows[-1].unix_second
        and rows[-1].retained_bytes > after.retained_bytes
        and assess_memory_series(samples).pattern is MemoryPattern.SUSTAINED_RETENTION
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
        except ValueError:
            pass  # Invalid normalized telemetry is a material gap.
    incomplete = replace(
        claim, missing_evidence=("Complete retention and post-GC impact required",)
    )
    return evaluate_evidence_gate(incomplete, resolution, rules=rules, at=at)
