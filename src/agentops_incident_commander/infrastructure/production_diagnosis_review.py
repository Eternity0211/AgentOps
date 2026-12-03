"""Persist the exact production report and route it through deterministic Evidence review."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import datetime
from hashlib import sha256
from secrets import token_bytes
from typing import cast

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application import (
    evaluate_evidence_gate,
    evidence_gate_decision_fingerprint,
    model_call_trace_fingerprint,
    resolve_gate_evidence_references,
)
from agentops_incident_commander.domain import (
    ActorId,
    ArtifactStorage,
    AuditEvent,
    AuditEventId,
    AuditTarget,
    CausationId,
    CorrelationId,
    EvidenceGateDecision,
    EvidenceGateOutcome,
    EvidenceGateRules,
    InvalidDomainValueError,
    ModelCallId,
    ModelCallTrace,
    OpaqueIdentifier,
    Principal,
    RedactableValue,
    RedactionTransformId,
    Role,
    SemanticVersion,
    Sha256Digest,
    TenantId,
    WorkflowRunId,
    as_utc,
    redact_sensitive_data,
    utc_now,
)
from agentops_incident_commander.workflows import (
    DiagnosisGraphState,
    DiagnosisReport,
    DiagnosisReportRecord,
    GateNodeResult,
    GateRoute,
    GraphPhase,
    HypothesisNodeResult,
    diagnosis_report_fingerprint,
    node_operation_id,
)
from agentops_incident_commander.workflows.diagnosis import DiagnosisDisposition

from .persistence.repositories import (
    DIAGNOSIS_REPORT_AUDIT_SCHEMA_VERSION,
    AuditRepository,
    DiagnosisReportRepository,
    EvidenceGateRepository,
    ModelCallTraceRepository,
)
from .persistence.runtime_ports import PostgresWorkflowEvidenceStore
from .production_model_invoker import ProductionDiagnosisModelInvoker

_ACTOR = ActorId("agentops-diagnosis-worker")
_REPORT_VERSION = SemanticVersion("1.0.0")


class ProductionDiagnosisReview:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        invoker: ProductionDiagnosisModelInvoker,
        artifacts: ArtifactStorage,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._sessions = sessions
        self._invoker = invoker
        self._artifacts = artifacts
        self._evidence = PostgresWorkflowEvidenceStore(sessions)
        self._rules = EvidenceGateRules()
        self._clock = clock

    async def hypothesize(
        self, state: DiagnosisGraphState, *, operation_id: str
    ) -> HypothesisNodeResult:
        _require_operation(state, GraphPhase.HYPOTHESIS, "hypothesis", operation_id)
        call_id = ModelCallId(f"model-{operation_id}")
        async with self._sessions() as session:
            stored = await self._load_report(session, state, call_id)
        if stored is not None:
            return _hypothesis_result(stored[1])

        def validate_report(report: DiagnosisReport) -> None:
            _require_report_evidence(report, state)
            redaction = redact_sensitive_data(
                cast(RedactableValue, report.model_dump(mode="json")),
                transform_id=RedactionTransformId(f"report-check-{operation_id}"),
                lineage_key=token_bytes(32),
            )
            if redaction.lineage:
                raise InvalidDomainValueError("production Diagnosis report contains sensitive text")

        async def persist_report(
            session: AsyncSession, report: DiagnosisReport, trace: ModelCallTrace
        ) -> None:
            if trace.completed_at is None:
                raise InvalidDomainValueError("Diagnosis report requires a terminal model trace")
            record = DiagnosisReportRecord(
                TenantId(state.tenant_id),
                WorkflowRunId(state.workflow_run_id),
                call_id,
                report,
                diagnosis_report_fingerprint(report),
                trace.completed_at,
            )
            _require_report_scope(record, trace, state)
            _hypothesis_result(trace)
            await DiagnosisReportRepository(session).record(record, _report_audit(record, trace))

        proposal = await self._invoker.invoke(
            state,
            node="hypothesis",
            operation_id=operation_id,
            output_schema=DiagnosisReport,
            output_version=_REPORT_VERSION,
            validate_proposal=validate_report,
            persist_proposal=persist_report,
        )
        return _hypothesis_result(proposal.trace)

    async def evaluate_evidence_gate(
        self, state: DiagnosisGraphState, *, operation_id: str
    ) -> GateNodeResult:
        _require_operation(state, GraphPhase.EVIDENCE_REVIEW, "evidence_gate", operation_id)
        # node_operation_id only consumes the sequence, graph version, tenant and workflow ID.
        previous = state.model_copy(update={"checkpoint_sequence": state.checkpoint_sequence - 1})
        call_id = ModelCallId(f"model-{node_operation_id(previous, 'hypothesis')}")
        if (
            state.checkpoint_sequence < 1
            or not state.model_call_ids
            or state.model_call_ids[-1] != call_id.value
        ):
            raise InvalidDomainValueError(
                "Evidence review does not reference its hypothesis operation"
            )
        async with self._sessions() as session:
            stored = await self._load_report(session, state, call_id)
            if stored is None:
                raise InvalidDomainValueError("Evidence review has no committed Diagnosis report")
            report, trace = stored
            replay = await self._load_gate(session, state, report, operation_id)
            if replay is not None:
                return replay

        at = as_utc(self._clock())
        if at < report.produced_at:
            raise InvalidDomainValueError("Evidence review clock predates the Diagnosis report")
        candidates = _gate_candidates(report.report)
        reader = Principal(_ACTOR, report.tenant_id, frozenset({Role.VIEWER}))
        async with asyncio.timeout(30):
            resolutions = [
                await resolve_gate_evidence_references(
                    report.report.evidence_gate_claim(candidate),
                    tenant_id=report.tenant_id,
                    principal=reader,
                    reader=self._evidence,
                    artifact_storage=self._artifacts,
                    at=at,
                )
                for candidate in candidates
            ]
        decisions = tuple(
            evaluate_evidence_gate(
                report.report.evidence_gate_claim(candidate), resolution, rules=self._rules, at=at
            )
            for candidate, resolution in zip(candidates, resolutions, strict=True)
        )
        result = _route(state, report, decisions)
        lock = int.from_bytes(
            sha256(f"diagnosis-gate:{operation_id}".encode()).digest()[:8], "big", signed=True
        )
        async with self._sessions.begin() as session:
            if not await session.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": lock}
            ):
                raise InvalidDomainValueError("Evidence review commit is busy")
            replay = await self._load_gate(session, state, report, operation_id)
            if replay is not None:
                return replay
            audit = AuditRepository(session)
            for index, (decision, resolution) in enumerate(
                zip(decisions, resolutions, strict=True)
            ):
                event = _event(
                    trace,
                    f"gate-{operation_id}-{index}",
                    "evidence.gate_decided",
                    "evidence_gate/v1",
                    "evidence.gate_decision",
                    decision.input_fingerprint.value,
                    decision.input_fingerprint,
                    evidence_gate_decision_fingerprint(decision),
                    at,
                )
                await EvidenceGateRepository(session).record(
                    tenant_id=report.tenant_id,
                    claim=report.report.evidence_gate_claim(decision.candidate_id),
                    evidence=resolution.verified_evidence,
                    rules=self._rules,
                    decision=decision,
                    audit_event=event,
                )
                if await audit.get_for_tenant(event.id, report.tenant_id) is None:
                    await audit.append(event)
            await audit.append(
                _event(
                    trace,
                    f"gate-route-{operation_id}",
                    "diagnosis.gate_routed",
                    "diagnosis-gate/v1",
                    "diagnosis.gate_route",
                    call_id.value,
                    report.report_fingerprint,
                    Sha256Digest(result.decision_fingerprint),
                    at,
                )
            )
        return result

    @staticmethod
    async def _load_report(
        session: AsyncSession, state: DiagnosisGraphState, call_id: ModelCallId
    ) -> tuple[DiagnosisReportRecord, ModelCallTrace] | None:
        tenant = TenantId(state.tenant_id)
        record = await DiagnosisReportRepository(session).for_call(tenant, call_id)
        if record is None:
            return None
        trace = await ModelCallTraceRepository(session).get(tenant, call_id)
        if trace is None:
            raise InvalidDomainValueError("Diagnosis report model trace is unavailable")
        _require_report_scope(record, trace, state)
        expected = _report_audit(record, trace)
        stored = await AuditRepository(session).get_for_tenant(expected.id, tenant)
        if stored is None or stored.event != expected:
            raise InvalidDomainValueError("Diagnosis report audit binding does not match")
        return record, trace

    @staticmethod
    async def _load_gate(
        session: AsyncSession,
        state: DiagnosisGraphState,
        report: DiagnosisReportRecord,
        operation_id: str,
    ) -> GateNodeResult | None:
        reader = AuditRepository(session)
        route = await reader.get_for_tenant(
            AuditEventId(f"gate-route-{operation_id}"), report.tenant_id
        )
        if route is None:
            return None
        decisions = []
        for index, candidate in enumerate(_gate_candidates(report.report)):
            stored = await reader.get_for_tenant(
                AuditEventId(f"gate-{operation_id}-{index}"), report.tenant_id
            )
            event = stored.event if stored is not None else None
            if (
                event is None
                or not _gate_audit_scope(event, state)
                or (
                    event.type != "evidence.gate_decided"
                    or event.payload_schema_version != "evidence_gate/v1"
                    or event.target.type != "evidence.gate_decision"
                    or event.request_hash is None
                    or event.target.id.value != event.request_hash.value
                    or event.occurred_at != route.event.occurred_at
                )
            ):
                raise InvalidDomainValueError("Evidence review candidate audit is unavailable")
            decision = await EvidenceGateRepository(session).get(
                tenant_id=report.tenant_id,
                incident_id=report.incident_id,
                candidate_id=candidate,
                input_fingerprint=event.request_hash,
            )
            if decision is None or event.result_hash != evidence_gate_decision_fingerprint(
                decision
            ):
                raise InvalidDomainValueError(
                    "Evidence review decision audit binding does not match"
                )
            decisions.append(decision)
        result = _route(state, report, tuple(decisions))
        event = route.event
        if not _gate_audit_scope(event, state) or (
            event.type != "diagnosis.gate_routed"
            or event.payload_schema_version != "diagnosis-gate/v1"
            or event.target
            != AuditTarget("diagnosis.gate_route", OpaqueIdentifier(report.model_call_id.value))
            or event.request_hash != report.report_fingerprint
            or event.result_hash != Sha256Digest(result.decision_fingerprint)
        ):
            raise InvalidDomainValueError("Evidence review route audit binding does not match")
        return result


def _gate_candidates(report: DiagnosisReport) -> tuple[str, ...]:
    # A report-level gap precludes candidate admission by every consumer of the Gate rows.
    return (
        ()
        if report.missing_evidence
        else tuple(candidate.candidate_id for candidate in report.candidates)
    )


def _route(
    state: DiagnosisGraphState,
    report: DiagnosisReportRecord,
    decisions: tuple[EvidenceGateDecision, ...],
) -> GateNodeResult:
    if any(decision.outcome is EvidenceGateOutcome.PASS for decision in decisions):
        route, code = GateRoute.PASS, None
    elif report.report.disposition in (
        DiagnosisDisposition.REFUSED,
        DiagnosisDisposition.HUMAN_HANDOFF,
    ):
        route, code = GateRoute.HUMAN_HANDOFF, "DIAGNOSIS_HANDOFF"
    else:
        budget = state.budgets
        replan = (
            budget.used_replans < budget.max_replans
            and budget.used_steps < budget.max_steps
            and budget.used_tool_calls < budget.max_tool_calls
            and budget.max_model_calls - budget.used_model_calls >= 2
            and budget.used_tokens < budget.max_tokens
        )
        route = GateRoute.REPLAN if replan else GateRoute.HUMAN_HANDOFF
        code = "EVIDENCE_GATE_NOT_PASSED"
    payload = json.dumps(
        [
            report.report_fingerprint.value,
            route.value,
            code,
            [evidence_gate_decision_fingerprint(item).value for item in decisions],
        ],
        separators=(",", ":"),
    )
    return GateNodeResult(sha256(payload.encode()).hexdigest(), route, code)


def _require_operation(
    state: DiagnosisGraphState, phase: GraphPhase, node: str, operation_id: str
) -> None:
    if state.phase is not phase or node_operation_id(state, node) != operation_id:
        raise InvalidDomainValueError("Diagnosis review operation does not match its checkpoint")


def _require_report_scope(
    record: DiagnosisReportRecord, trace: ModelCallTrace, state: DiagnosisGraphState
) -> None:
    if (
        record.tenant_id.value != state.tenant_id
        or record.incident_id.value != state.incident_id
        or record.workflow_run_id.value != state.workflow_run_id
        or trace.id != record.model_call_id
        or trace.node != "diagnosis.hypothesis"
        or trace.prompt.prompt_id.value != state.prompt.prompt_id
        or trace.prompt.version.value != state.prompt.version
        or trace.prompt_fingerprint.value != state.prompt.content_fingerprint
        or trace.correlation_id.value != state.correlation_id
        or trace.causation_id.value != state.causation_id
    ):
        raise InvalidDomainValueError("Diagnosis report does not match its checkpoint scope")
    _require_report_evidence(record.report, state)


def _require_report_evidence(report: DiagnosisReport, state: DiagnosisGraphState) -> None:
    if report.incident_id != state.incident_id:
        raise InvalidDomainValueError("Diagnosis report does not match its incident")
    claimed = {
        identifier
        for candidate in report.candidates
        for identifier in (
            *candidate.supporting_evidence_ids,
            *candidate.counter_evidence_ids,
        )
    }
    if not claimed <= set(state.evidence_ids):
        raise InvalidDomainValueError("Diagnosis report cites Evidence outside the checkpoint")


def _hypothesis_result(trace: ModelCallTrace) -> HypothesisNodeResult:
    metering = trace.metering
    if metering is None or metering.token_usage is None or metering.cost is None:
        raise InvalidDomainValueError("Diagnosis report model metering is unavailable")
    return HypothesisNodeResult(
        trace.id.value, metering.token_usage.total_tokens, metering.cost.amount_nanounits
    )


def _gate_audit_scope(event: AuditEvent, state: DiagnosisGraphState) -> bool:
    return (
        event.actor_id == _ACTOR
        and event.correlation_id == CorrelationId(state.correlation_id)
        and event.causation_id == CausationId(state.causation_id)
    )


def _report_audit(record: DiagnosisReportRecord, trace: ModelCallTrace) -> AuditEvent:
    return _event(
        trace,
        f"report-{trace.id.value}",
        "diagnosis.report_recorded",
        DIAGNOSIS_REPORT_AUDIT_SCHEMA_VERSION,
        "diagnosis.report",
        record.report_fingerprint.value,
        model_call_trace_fingerprint(trace),
        record.report_fingerprint,
        record.produced_at,
    )


def _event(
    trace: ModelCallTrace,
    event_id: str,
    event_type: str,
    schema: str,
    target_type: str,
    target_id: str,
    request: Sha256Digest,
    result: Sha256Digest,
    at: datetime,
) -> AuditEvent:
    return AuditEvent(
        id=AuditEventId(event_id),
        tenant_id=trace.tenant_id,
        type=event_type,
        event_version=1,
        payload_schema_version=schema,
        actor_id=_ACTOR,
        correlation_id=trace.correlation_id,
        causation_id=trace.causation_id,
        target=AuditTarget(target_type, OpaqueIdentifier(target_id)),
        occurred_at=at,
        request_hash=request,
        result_hash=result,
    )
