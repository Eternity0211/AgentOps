"""Separate, non-remediating development hypothesis for process memory growth."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from itertools import pairwise

from agentops_incident_commander.application import (
    evaluate_evidence_gate,
    resolve_gate_evidence_references,
)
from agentops_incident_commander.domain import (
    Evidence,
    EvidenceGateDecision,
    EvidenceGateRules,
    EvidenceSourceType,
    Principal,
    PromptInjectionStatus,
    RootCauseEvidenceClaim,
    TrustClassification,
)
from evaluation.live_evidence import ExperimentEvidence
from evaluation.recall_memory_gate import _Capture, chronological
from evaluation.recall_telemetry import _records, trace_samples
from evaluation.resident_adapter import PROBE, Resident


class ResidentRule(StrEnum):
    ORIGINAL = "process-retention-v1"
    CONTINUOUS = "process-retention-v2"


def _resident(item: Evidence, data: bytes) -> Resident:
    rows = _records(item, data, "order", "metrics")
    if len(rows) != 1 or json.loads(json.loads(data)["provenance"])["probe"] != PROBE:
        raise ValueError("invalid resource probe")
    return Resident.model_validate(rows[0])


def supports(items: tuple[Evidence, ...], capture: _Capture, rule: ResidentRule) -> bool:
    if (
        len(items) != 3
        or len({e.lineage.workflow_run_id for e in items}) != 1
        or len({e.lineage.tool_call_id for e in items}) != 3
        or any(
            e.trust != TrustClassification.DIRECT_OBSERVATION
            or e.prompt_injection_status != PromptInjectionStatus.NONE
            for e in items
        )
    ):
        return False
    (trace,) = (e for e in items if e.source_type == EvidenceSourceType.TRACE)
    first, last = sorted(
        (e for e in items if e.source_type == EvidenceSourceType.METRIC),
        key=lambda e: e.observed_from,
    )
    if not (
        first.observed_to <= trace.observed_from < trace.observed_to <= last.observed_from
        and last.observed_to - first.observed_from <= timedelta(seconds=30)
    ):
        return False
    before = _resident(first, capture.payloads[first.artifact_id])
    after = _resident(last, capture.payloads[last.artifact_id])
    readings = trace_samples(trace, capture.payloads[trace.artifact_id], "order")
    # One allocation per observation in the isolated simulator. A counter
    # jump can hide a release even when retained bytes never visibly fall.
    if rule is ResidentRule.CONTINUOUS and any(
        right.release_count != left.release_count
        or right.allocation_count != left.allocation_count + 1
        or right.retained_bytes <= left.retained_bytes
        for left, right in pairwise(readings)
    ):
        return False
    final = readings[-1].observed_at_unix_nano
    delta = readings[-1].retained_bytes - readings[0].retained_bytes
    return (
        before.identity == after.identity
        and delta > 0
        and after.anonymous_bytes - before.anonymous_bytes >= delta
        and chronological(readings, final, final)
    )


async def evaluate_resident(
    store: ExperimentEvidence, principal: Principal, *, rule: ResidentRule = ResidentRule.ORIGINAL
) -> EvidenceGateDecision:
    return await replay_resident(store, principal, datetime.now(UTC), rule=rule)


async def replay_resident(
    store: ExperimentEvidence,
    principal: Principal,
    at: datetime,
    *,
    rule: ResidentRule = ResidentRule.ORIGINAL,
) -> EvidenceGateDecision:
    """Replay only archived development artifacts at their original decision time."""
    capture = _Capture(store.storage)
    claim = RootCauseEvidenceClaim(store.incident, rule.value, tuple(store.records))
    resolution = await resolve_gate_evidence_references(
        claim,
        tenant_id=store.tenant,
        principal=principal,
        reader=store,
        artifact_storage=capture,
        at=at,
    )
    try:
        supported = not resolution.reasons and supports(resolution.verified_evidence, capture, rule)
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
        supported = False
    if not supported:
        claim = replace(claim, missing_evidence=("Coherent retention and process growth required",))
    return evaluate_evidence_gate(claim, resolution, rules=EvidenceGateRules(), at=at)
