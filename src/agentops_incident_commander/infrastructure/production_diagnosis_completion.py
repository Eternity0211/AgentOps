"""Publish a completed Diagnosis checkpoint to its Incident exactly once."""

from __future__ import annotations

import json
from dataclasses import replace
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application.investigation_job import (
    INVESTIGATION_JOB_SCHEMA_VERSION,
    INVESTIGATION_JOB_TYPE,
    InvestigationRunRequest,
)
from agentops_incident_commander.domain import (
    ActorId,
    AuditEvent,
    AuditEventId,
    AuditTarget,
    CausationId,
    CorrelationId,
    EventMetadata,
    EventReason,
    IncidentId,
    IncidentState,
    InvalidDomainValueError,
    JobStatus,
    OpaqueIdentifier,
    Sha256Digest,
    TenantId,
    utc_now,
)
from agentops_incident_commander.workflows import (
    DiagnosisGraphState,
    DiagnosisRuntimeContext,
    GraphPhase,
    canonical_graph_state_bytes,
)

from .checkpoints import DiagnosisCheckpointIdentity
from .diagnosis_runtime import (
    CheckpointExecutionStatus,
    DiagnosisRunOutcome,
    DiagnosisWorkflowRunner,
)
from .persistence.models import JobRow
from .persistence.repositories import AuditRepository, IncidentRepository

_ACTOR = ActorId("agentops-diagnosis-worker")
_DESTINATIONS = {
    GraphPhase.COMPLETE: (IncidentState.EVIDENCE_REVIEW,),
    GraphPhase.HUMAN_HANDOFF: (IncidentState.EVIDENCE_REVIEW, IncidentState.NEEDS_HUMAN),
}


class PublishingDiagnosisRunner:
    def __init__(
        self,
        runner: DiagnosisWorkflowRunner,
        sessions: async_sessionmaker[AsyncSession],
        request: InvestigationRunRequest,
        worker_id: OpaqueIdentifier,
    ) -> None:
        self._runner = runner
        self._sessions = sessions
        self._request = request
        self._worker_id = worker_id
        self._identity = DiagnosisCheckpointIdentity(
            request.tenant_id.value,
            request.incident_id.value,
            request.workflow_run_id.value,
            request.correlation_id.value,
            request.causation_id.value,
        )

    async def run_or_resume(
        self, initial_state: DiagnosisGraphState, runtime: DiagnosisRuntimeContext
    ) -> DiagnosisRunOutcome:
        outcome = await self._runner.run_or_resume(initial_state, runtime)
        await self.publish(outcome)
        return outcome

    async def publish(self, outcome: DiagnosisRunOutcome) -> None:
        state, checkpoint = outcome.state, outcome.checkpoint
        self._identity.require_matches(state)
        state_digest = sha256(canonical_graph_state_bytes(state)).hexdigest()
        if (
            checkpoint.status is not CheckpointExecutionStatus.COMPLETE
            or checkpoint.thread_id != self._identity.thread_id
            or checkpoint.phase is not state.phase
            or checkpoint.workflow_run_id != state.workflow_run_id
            or checkpoint.checkpoint_sequence != state.checkpoint_sequence
            or checkpoint.state_fingerprint != state_digest
        ):
            raise InvalidDomainValueError(
                "Diagnosis outcome does not match its terminal checkpoint"
            )
        if state.phase is GraphPhase.CANCELLED:
            return
        destinations = _DESTINATIONS.get(state.phase)
        if destinations is None:
            raise InvalidDomainValueError("Diagnosis checkpoint has no terminal disposition")
        tenant, incident_id = TenantId(state.tenant_id), IncidentId(state.incident_id)
        event_key = sha256(
            json.dumps([state.tenant_id, state.workflow_run_id], separators=(",", ":")).encode()
        ).hexdigest()
        request_hash = Sha256Digest(
            sha256(json.dumps([checkpoint.checkpoint_id, state_digest]).encode()).hexdigest()
        )
        result_hash = Sha256Digest(
            sha256(
                json.dumps([destination.value for destination in destinations]).encode()
            ).hexdigest()
        )
        async with self._sessions.begin() as session:
            incidents, audit = IncidentRepository(session), AuditRepository(session)
            incident = await incidents.get_for_tenant(incident_id, tenant, for_update=True)
            if incident is None:
                raise InvalidDomainValueError("Diagnosis Incident is outside its tenant")
            metadata = EventMetadata(
                actor_id=_ACTOR,
                reason=EventReason("Publish the completed Diagnosis checkpoint"),
                correlation_id=CorrelationId(state.correlation_id),
                causation_id=CausationId(state.causation_id),
                occurred_at=max(utc_now(), incident.updated_at),
            )
            event = AuditEvent(
                id=AuditEventId(f"diagnosis-published-{event_key}"),
                tenant_id=tenant,
                type="diagnosis.terminal_published",
                event_version=1,
                payload_schema_version="diagnosis-terminal/v1",
                actor_id=metadata.actor_id,
                correlation_id=metadata.correlation_id,
                causation_id=metadata.causation_id,
                target=AuditTarget("incident.lifecycle", OpaqueIdentifier(state.incident_id)),
                occurred_at=metadata.occurred_at,
                request_hash=request_hash,
                result_hash=result_hash,
            )
            replay = await audit.get_for_tenant(event.id, tenant)
            if replay is not None:
                if replay.event != replace(event, occurred_at=replay.event.occurred_at):
                    raise InvalidDomainValueError("Diagnosis terminal publication binding differs")
                return
            if incident.state is IncidentState.CANCELLED:
                return
            latest = await session.scalar(
                select(JobRow)
                .where(
                    JobRow.tenant_id == state.tenant_id,
                    JobRow.incident_id == state.incident_id,
                    JobRow.type == INVESTIGATION_JOB_TYPE,
                    JobRow.schema_version == INVESTIGATION_JOB_SCHEMA_VERSION,
                )
                .order_by(JobRow.sequence.desc())
                .limit(1)
                .with_for_update()
            )
            if (
                latest is None
                or latest.id != self._request.job_id.value
                or latest.status != JobStatus.LEASED.value
                or latest.lease_owner != self._worker_id.value
                or latest.attempt_count != self._request.attempt
                or latest.lease_expires_at is None
                or latest.lease_expires_at <= utc_now()
                or (latest.workflow_run_id, latest.correlation_id, latest.causation_id)
                != (state.workflow_run_id, state.correlation_id, state.causation_id)
                or incident.state is not IncidentState.INVESTIGATING
            ):
                raise InvalidDomainValueError(
                    "Diagnosis outcome does not own the Incident lifecycle"
                )
            for destination in destinations:
                change = incident.transition(
                    destination, expected_version=incident.version, metadata=metadata
                )
                if change.incident.state is not destination:
                    raise InvalidDomainValueError("Diagnosis publication was interrupted")
                await incidents.apply(change)
                incident = change.incident
            await audit.append(event)
