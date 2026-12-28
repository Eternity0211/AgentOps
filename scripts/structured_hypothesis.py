"""Development-only structured hypotheses for verified three-record captures."""

import json
from datetime import datetime
from typing import Annotated, Any, Literal

from evaluation.live_evidence import ExperimentEvidence
from pydantic import Field

from agentops_incident_commander.domain import validate_evidence_content
from agentops_incident_commander.workflows.diagnosis import (
    MAX_CANDIDATE_EVIDENCE,
    MAX_MISSING_EVIDENCE,
    BoundedText,
    CounterEvidenceTreatment,
    DiagnosisDisposition,
    DiagnosisReport,
    Identifier,
    RootCauseCandidate,
    ShortText,
    StrictDiagnosisModel,
    diagnosis_report_fingerprint,
)
from scripts import check_reservation_reports as reservation
from scripts import check_retention_reports as retention
from scripts.replay_checkout_gate import PRINCIPAL


class Reservation(StrictDiagnosisModel):
    service: Literal["inventory"]
    mechanism: Literal["redis-timeout"]


class Retention(StrictDiagnosisModel):
    service: Literal["order"]
    mechanism: Literal["continuous-retention"]


class Proposal(StrictDiagnosisModel):
    schema_version: Literal["structured-hypothesis/1.0.0"]
    incident_id: Identifier
    hypothesis: Annotated[Reservation | Retention, Field(discriminator="mechanism")]
    supporting_evidence_ids: tuple[Identifier, ...] = Field(
        min_length=1, max_length=MAX_CANDIDATE_EVIDENCE
    )
    counter_evidence_ids: tuple[Identifier, ...] = Field(max_length=MAX_CANDIDATE_EVIDENCE)
    counter_evidence_treatment: CounterEvidenceTreatment
    counter_evidence_explanation: ShortText | None
    missing_evidence: tuple[ShortText, ...] = Field(max_length=MAX_MISSING_EVIDENCE)
    report_gaps: tuple[ShortText, ...] = Field(max_length=MAX_MISSING_EVIDENCE)
    confidence_basis_points: int = Field(ge=0, le=10000)
    uncertainty: ShortText
    explanation: BoundedText

    def report(self) -> DiagnosisReport:
        redis = isinstance(self.hypothesis, Reservation)
        candidate = RootCauseCandidate(
            candidate_id="inventory-redis-reservation-timeout" if redis else "order-retention",
            rank=1,
            statement=reservation.STATEMENT if redis else retention.STATEMENT,
            supporting_evidence_ids=self.supporting_evidence_ids,
            counter_evidence_ids=self.counter_evidence_ids,
            counter_evidence_treatment=self.counter_evidence_treatment,
            counter_evidence_explanation=self.counter_evidence_explanation,
            missing_evidence=self.missing_evidence,
            uncertainty=self.uncertainty,
            confidence_basis_points=self.confidence_basis_points,
        )
        return DiagnosisReport(
            schema_version="1.0.0",
            incident_id=self.incident_id,
            disposition=DiagnosisDisposition.CANDIDATES,
            candidates=(candidate,),
            missing_evidence=self.report_gaps,
            explanation=self.explanation,
        )


def bound(store: ExperimentEvidence, scope: Reservation | Retention, at: datetime) -> bool:
    expected = (
        [
            ("query_metrics", "dependency-interval/1.1.0"),
            ("query_logs", "dependency-interval/1.1.0"),
            ("query_traces", "reservation-observations/1.0.0"),
        ]
        if isinstance(scope, Reservation)
        else [("query_metrics", "order-rss-anon/1.0.0")] * 2
        + [("query_traces", "memory-attributes/1.0.0")]
    )
    if len(store.records) != len(expected):
        return False
    for e, (tool, policy) in zip(store.records.values(), expected, strict=True):
        if (
            e.incident_id != store.incident
            or e.tenant_id != PRINCIPAL.tenant_id
            or e.lineage.workflow_run_id != store.workflow
            or e.tool_name != tool
            or e.is_expired(at=at)
            or e.collected_at > at
        ):
            return False
        artifact = store.storage.retrieve(
            e.artifact_id, incident_id=store.incident, principal=PRINCIPAL, at=at
        )
        validate_evidence_content(e, artifact, at=at)
        spec = json.loads(json.loads(artifact.content)["provenance"])
        if (
            spec.get("service") != scope.service
            or spec.get("call_id") != e.lineage.tool_call_id.value
            or spec.get("summary_policy", spec.get("probe")) != policy
        ):
            return False
    return True


def parse(raw: bytes) -> Proposal:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate proposal field")
        return fields

    # Reject ambiguous objects at every depth before validating the wire schema.
    json.loads(raw, object_pairs_hook=unique)
    return Proposal.model_validate_json(raw)


async def review(store: ExperimentEvidence, raw: bytes, at: datetime) -> dict[str, Any]:
    """Run after archive verification. Only typed fields select the evidence rule."""
    proposal = parse(raw)
    report = proposal.report()
    if report.incident_id != store.incident.value or not bound(store, proposal.hypothesis, at):
        decision = dict(refusals=["unbound_hypothesis"], gate=None)
    else:
        check = (
            reservation.review if isinstance(proposal.hypothesis, Reservation) else retention.review
        )
        decision = await check(store, report, at)
    return dict(**decision, report_sha256=diagnosis_report_fingerprint(report).value)
