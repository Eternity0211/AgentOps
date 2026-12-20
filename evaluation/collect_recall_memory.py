"""Bounded development acquisition through the local read-only Gateway."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from agentops_incident_commander.application import ToolCallRequest, ToolGateway
from agentops_incident_commander.domain import (
    CausationId,
    CorrelationId,
    EvidenceGateDecision,
    EvidenceId,
    IncidentId,
    Principal,
    RootCauseEvidenceClaim,
    ToolCallId,
    ToolRegistry,
    WorkflowRunId,
    as_utc,
    validate_evidence_content,
)
from evaluation.autonomous_diagnosis import JournalAudit
from evaluation.live_evidence import ExperimentEvidence
from evaluation.live_gateway import VERSION, LocalReadAdapter, local_definitions
from evaluation.memory_evidence import GcPhase
from evaluation.memory_trace_adapter import MemoryTraceAdapter
from evaluation.recall_memory_gate import chronological, evaluate_memory_claim
from evaluation.recall_telemetry import nanos, trace_samples
from evaluation.resident_adapter import ResidentAdapter


async def collect_memory_evidence(
    root: Path,
    incident: IncidentId,
    principal: Principal,
    service: str,
    start: datetime,
    end: datetime,
    journal: Callable[[dict[str, Any]], None],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> EvidenceGateDecision:
    """Run a fresh development probe. Gateway and storage failures propagate to the caller."""
    workflow = WorkflowRunId("recall-" + uuid4().hex)
    correlation = CorrelationId("corr-" + uuid4().hex)
    if as_utc(end) > datetime.now(UTC):
        raise ValueError("future window")

    async def read(
        tool: str, left: datetime, right: datetime, existing: ExperimentEvidence | None = None
    ) -> ExperimentEvidence:
        adapter = MemoryTraceAdapter if tool == "query_traces" else LocalReadAdapter
        return await acquire(
            root,
            incident,
            principal,
            service,
            workflow,
            correlation,
            journal,
            tool,
            adapter(tool, left, right, transport=transport),
            existing,
        )

    store = await read("query_traces", start, end)
    trace = next(iter(store.records.values()))
    now = datetime.now(UTC)
    content = store.storage.retrieve(
        trace.artifact_id, incident_id=incident, principal=principal, at=now
    )
    validate_evidence_content(trace, content, at=now)
    gap: tuple[str, ...]
    try:
        samples = trace_samples(trace, content.content, service)
        after = max(s.observed_at_unix_nano for s in samples if s.gc_phase is GcPhase.AFTER)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        gap = ("Valid retention series with GC required",)
    else:
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        left = epoch + timedelta(milliseconds=after // 1_000_000 + 1)
        right = epoch + timedelta(milliseconds=samples[-1].observed_at_unix_nano // 1_000_000)
        if right > left and chronological(samples, nanos(left), nanos(right)):
            store = await read("query_metrics", left, right, store)
            gap = ()
        else:
            gap = ("Sustained growth and post-GC observation interval required",)
    claim = RootCauseEvidenceClaim(
        incident, "memory-retention", tuple(store.records), missing_evidence=gap
    )
    decision = await evaluate_memory_claim(
        claim,
        service=service,
        tenant_id=principal.tenant_id,
        principal=principal,
        reader=store,
        storage=store.storage,
        at=datetime.now(UTC),
    )

    journal(
        {
            "kind": "memory-gate.v1",
            "workflow": workflow.value,
            "incident": incident.value,
            "at": decision.evaluated_at.isoformat(),
            "outcome": decision.outcome.value,
            "reasons": [reason.code.value for reason in decision.reasons],
            "evidence_ids": [item.value for item in decision.evaluated_evidence_ids],
            "missing": list(gap),
        }
    )
    return decision


async def acquire(
    root: Path,
    incident: IncidentId,
    principal: Principal,
    service: str,
    workflow: WorkflowRunId,
    correlation: CorrelationId,
    journal: Callable[[dict[str, Any]], None],
    tool: str,
    adapter: LocalReadAdapter | ResidentAdapter,
    existing: ExperimentEvidence | None = None,
) -> ExperimentEvidence:
    expected = "query_metrics" if isinstance(adapter, ResidentAdapter) else adapter.tool
    if tool != expected or tool not in {"query_metrics", "query_traces"}:
        raise ValueError("unexpected acquisition tool")
    definition = next(d for d in local_definitions() if d.name == tool)

    gateway = ToolGateway(
        ToolRegistry((definition,)),
        {definition.identity: adapter},
        JournalAudit(journal),
        audit_id_factory=lambda: "audit-" + uuid4().hex,
    )
    call = ToolCallId("call-" + uuid4().hex)
    response = await gateway.invoke_diagnosis(
        ToolCallRequest(
            call,
            tool,
            VERSION,
            incident,
            workflow,
            principal,
            correlation,
            CausationId(workflow.value),
            json.dumps({"service": service}, separators=(",", ":")),
        )
    )
    value = response.result()
    spec = json.loads(value["provenance"])
    if isinstance(adapter, ResidentAdapter):
        left = datetime.fromisoformat(spec["window_start"])
        right = datetime.fromisoformat(spec["window_end"])
    else:
        left, right = adapter.start, adapter.end
    eid = "evidence-" + call.value
    store = ExperimentEvidence(
        root,
        incident.value,
        [{"id": eid, "source": value["source"], "summary": value["summary"]}],
        observed_from=as_utc(left),
        observed_to=as_utc(right),
        provenance_by_id={
            eid: {
                **spec,
                "call_id": call.value,
                "records_seen": value["records_seen"],
            }
        },
        existing=existing,
        tenant=principal.tenant_id.value,
        workflow=workflow.value,
    )
    if EvidenceId(eid) not in store.records:
        raise ValueError("telemetry refused by evidence inspection")
    return store
