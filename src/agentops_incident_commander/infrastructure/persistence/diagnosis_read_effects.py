"""Fence production read dispatch and record verified Evidence receipts in the audit ledger."""

from __future__ import annotations

from hashlib import sha256

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application.tool_gateway import ToolCallRequest
from agentops_incident_commander.domain import (
    AuditEvent,
    AuditEventId,
    AuditTarget,
    Evidence,
    EvidenceId,
    InvalidDomainValueError,
    OpaqueIdentifier,
    Sha256Digest,
    utc_now,
)

from .repositories import AuditRepository, EvidenceRepository

_SCHEMA = "diagnosis-read/v1"
_CLAIMED = "diagnosis.read_claimed"
_COMPLETED = "diagnosis.read_completed"


class PostgresDiagnosisReadEffects:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def claim(self, call: ToolCallRequest) -> EvidenceId | None:
        """Return a verified receipt or commit the one claim before external I/O."""
        key = int.from_bytes(
            sha256(f"{_SCHEMA}:{call.call_id.value}".encode()).digest()[:8], "big", signed=True
        )
        async with self._sessions.begin() as session:
            if not await session.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}
            ):
                raise InvalidDomainValueError("Diagnosis read claim is busy")
            receipt = await self._get(session, call, _COMPLETED)
            claim = await self._get(session, call, _CLAIMED)
            if receipt is not None:
                return await self._receipt(session, call, claim, receipt)
            if claim is not None:
                raise InvalidDomainValueError("Diagnosis read outcome is uncertain")
            await AuditRepository(session).append(
                _event(
                    call,
                    _CLAIMED,
                    AuditTarget("diagnosis.read", OpaqueIdentifier(call.call_id.value)),
                )
            )
            return None

    async def complete(self, call: ToolCallRequest, evidence_id: EvidenceId) -> None:
        async with self._sessions.begin() as session:
            claim = await self._get(session, call, _CLAIMED)
            _require_claim(call, claim)
            evidence = await _require_evidence(session, call, evidence_id)
            await AuditRepository(session).append(
                _event(
                    call,
                    _COMPLETED,
                    AuditTarget("evidence.record", OpaqueIdentifier(evidence.id.value)),
                    evidence.content_hash,
                )
            )

    async def evidence(self, call: ToolCallRequest) -> EvidenceId:
        async with self._sessions() as session:
            claim = await self._get(session, call, _CLAIMED)
            receipt = await self._get(session, call, _COMPLETED)
            if receipt is None:
                raise InvalidDomainValueError("Diagnosis read has no completed Evidence receipt")
            return await self._receipt(session, call, claim, receipt)

    @staticmethod
    async def _get(session: AsyncSession, call: ToolCallRequest, kind: str) -> AuditEvent | None:
        stored = await AuditRepository(session).get_for_tenant(
            _id(call, kind), call.principal.tenant_id
        )
        if stored is None:
            return None
        event = stored.event
        if (
            event.type != kind
            or event.event_version != 1
            or event.payload_schema_version != _SCHEMA
            or event.actor_id != call.principal.actor_id
            or event.request_hash != call.request_hash
            or event.correlation_id != call.correlation_id
            or event.causation_id != call.causation_id
        ):
            raise InvalidDomainValueError("Diagnosis read audit binding does not match")
        return event

    @staticmethod
    async def _receipt(
        session: AsyncSession,
        call: ToolCallRequest,
        claim: AuditEvent | None,
        receipt: AuditEvent,
    ) -> EvidenceId:
        _require_claim(call, claim)
        if receipt.target.type != "evidence.record":
            raise InvalidDomainValueError("Diagnosis read receipt target is invalid")
        evidence = await _require_evidence(session, call, EvidenceId(receipt.target.id.value))
        if receipt.result_hash != evidence.content_hash:
            raise InvalidDomainValueError("Diagnosis read receipt content hash does not match")
        return evidence.id


def _require_claim(call: ToolCallRequest, claim: AuditEvent | None) -> None:
    if (
        claim is None
        or claim.target.type != "diagnosis.read"
        or claim.target.id.value != call.call_id.value
        or claim.result_hash is not None
    ):
        raise InvalidDomainValueError("Diagnosis read claim is unavailable")


async def _require_evidence(
    session: AsyncSession, call: ToolCallRequest, evidence_id: EvidenceId
) -> Evidence:
    evidence = await EvidenceRepository(session).get(
        evidence_id, tenant_id=call.principal.tenant_id, incident_id=call.incident_id
    )
    if (
        evidence is None
        or evidence.is_expired(at=utc_now())
        or evidence.tool_name != call.tool_name
        or evidence.tool_version != call.tool_version.value
        or evidence.lineage.tool_call_id != call.call_id
        or evidence.lineage.workflow_run_id != call.workflow_run_id
    ):
        raise InvalidDomainValueError("Diagnosis read Evidence does not match its call scope")
    return evidence


def _id(call: ToolCallRequest, kind: str) -> AuditEventId:
    return AuditEventId(f"{kind}-{sha256(call.call_id.value.encode()).hexdigest()}")


def _event(
    call: ToolCallRequest, kind: str, target: AuditTarget, result_hash: Sha256Digest | None = None
) -> AuditEvent:
    return AuditEvent(
        id=_id(call, kind),
        tenant_id=call.principal.tenant_id,
        type=kind,
        event_version=1,
        payload_schema_version=_SCHEMA,
        actor_id=call.principal.actor_id,
        correlation_id=call.correlation_id,
        causation_id=call.causation_id,
        target=target,
        occurred_at=utc_now(),
        request_hash=call.request_hash,
        result_hash=result_hash,
    )
