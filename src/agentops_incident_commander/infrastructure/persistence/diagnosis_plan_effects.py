"""Commit the vetted Planning effect and its independent audit binding."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.domain import (
    ActorId,
    AuditEvent,
    AuditEventId,
    AuditTarget,
    InvalidDomainValueError,
    ModelCallId,
    ModelCallTrace,
    OpaqueIdentifier,
    Sha256Digest,
    TenantId,
    utc_now,
)

from .models import DiagnosisPlanEffectRow
from .repositories import AuditRepository, ModelCallTraceRepository

_EVENT_TYPE = "diagnosis.plan_compiled"
_TARGET_TYPE = "diagnosis.plan"


@dataclass(frozen=True, slots=True)
class StoredDiagnosisPlan:
    trace: ModelCallTrace
    proposal_json: str
    fingerprint: Sha256Digest


class PostgresDiagnosisPlanStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def load(self, tenant: TenantId, call_id: ModelCallId) -> StoredDiagnosisPlan | None:
        async with self._sessions() as session:
            trace = await ModelCallTraceRepository(session).get(tenant, call_id)
            if trace is None:
                return None
            row = await session.get(DiagnosisPlanEffectRow, call_id.value)
            if row is None:
                return None
            event = await AuditRepository(session).get_for_tenant(_audit_id(call_id), tenant)
            fingerprint = Sha256Digest(row.compiled_fingerprint)
            if event is None or (
                event.event.type != _EVENT_TYPE
                or event.event.target != _target(call_id)
                or event.event.correlation_id != trace.correlation_id
                or event.event.causation_id != trace.causation_id
                or event.event.request_hash != trace.response_hash
                or event.event.result_hash != fingerprint
            ):
                raise InvalidDomainValueError("stored Diagnosis plan audit binding does not match")
            return StoredDiagnosisPlan(trace, row.proposal_json, fingerprint)

    async def commit(self, effect: StoredDiagnosisPlan) -> None:
        trace = effect.trace
        async with self._sessions.begin() as session:
            await AuditRepository(session).append(
                AuditEvent(
                    id=_audit_id(trace.id),
                    tenant_id=trace.tenant_id,
                    type=_EVENT_TYPE,
                    event_version=1,
                    payload_schema_version="diagnosis-plan/v1",
                    actor_id=ActorId("agentops-diagnosis-worker"),
                    correlation_id=trace.correlation_id,
                    causation_id=trace.causation_id,
                    target=_target(trace.id),
                    occurred_at=utc_now(),
                    request_hash=trace.response_hash,
                    result_hash=effect.fingerprint,
                )
            )
            session.add(
                DiagnosisPlanEffectRow(
                    call_id=trace.id.value,
                    proposal_json=effect.proposal_json,
                    compiled_fingerprint=effect.fingerprint.value,
                )
            )


def _audit_id(call_id: ModelCallId) -> AuditEventId:
    return AuditEventId(f"plan-audit-{call_id.value}")


def _target(call_id: ModelCallId) -> AuditTarget:
    return AuditTarget(_TARGET_TYPE, OpaqueIdentifier(call_id.value))
