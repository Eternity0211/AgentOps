"""Offline gate replay for a pinned HTTP observation, without action or model access."""

import argparse
import asyncio
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from evaluation.live_evidence import ExperimentEvidence
from pydantic import TypeAdapter

from agentops_incident_commander.application.evidence_gate import (
    evaluate_evidence_gate,
    evidence_gate_decision_fingerprint,
    resolve_gate_evidence_references,
)
from agentops_incident_commander.domain import (
    ActorId,
    Evidence,
    EvidenceGateRules,
    Principal,
    Role,
    RootCauseEvidenceClaim,
    TenantId,
)
from scripts.develop_checkout_chain import WINDOWS, verified_result

PLAN = Path(__file__).resolve().parents[1] / "evaluation/recall_development/checkout-chain.json"
PUBLIC = PLAN.with_name("checkout-gate.json")
FILES = ("audit.json", "evidence-records.json", "evidence-records-1.json")
PRINCIPAL = Principal(ActorId("dev"), TenantId("local-evaluation"), frozenset({Role.OPERATOR}))
Row = dict[str, Any]


def restore(root: Path, pin: Row) -> tuple[ExperimentEvidence, datetime, Row]:
    if set(pin["sha256"]) != set(FILES):
        raise ValueError("unexpected archive layout")
    files = []
    for name in FILES:
        raw = (root / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != pin["sha256"][name]:
            raise ValueError("archive drift")
        files.append(json.loads(raw))
    audit = files[0]
    adapter = TypeAdapter(Evidence)
    records = [
        adapter.validate_json(json.dumps(row["evidence"]))
        for manifest in files[1:]
        for row in manifest
    ]
    if len(records) != 2 or [e.id.value for e in records] != audit["evidence_ids"]:
        raise ValueError("unbound citations")
    at = max(e.collected_at for e in records)
    store = ExperimentEvidence.restore(
        root,
        records,
        principal=PRINCIPAL,
        incident=records[0].incident_id.value,
        workflow=records[0].lineage.workflow_run_id.value,
        batch=1,
        at=at,
    )
    observed = verified_result(
        store,
        PRINCIPAL,
        datetime.fromisoformat(pin["start"]),
        datetime.fromisoformat(pin["end"]),
        at,
    )
    if observed != audit["result"] or observed != {k: v for k, v in pin.items() if k != "sha256"}:
        raise ValueError("summary drift")
    return store, at, observed


async def decide(store: ExperimentEvidence, claim: RootCauseEvidenceClaim, at: datetime) -> Row:
    resolution = await resolve_gate_evidence_references(
        claim,
        tenant_id=PRINCIPAL.tenant_id,
        principal=PRINCIPAL,
        reader=store,
        artifact_storage=store.storage,
        at=at,
    )
    decision = evaluate_evidence_gate(claim, resolution, rules=EvidenceGateRules(), at=at)
    return dict(
        outcome=decision.outcome.value,
        reasons=sorted({r.code.value for r in decision.reasons}),
        resolved=len(resolution.verified_evidence),
        at=at.isoformat(),
        decision_sha256=evidence_gate_decision_fingerprint(decision).value,
    )


async def replay(base: Path) -> Row:
    raw = PLAN.read_bytes()
    windows = json.loads(raw)["windows"]
    results = {}
    for name, _, _ in WINDOWS:
        store, at, observed = restore(base / name, windows[name])
        refs = tuple(store.records)
        candidate = "checkout-order-http-500"
        gaps = (
            ()
            if observed["corroborated_order_500"]
            else ("Matching checkout propagation and order HTTP 500 increase required",)
        )
        claim = RootCauseEvidenceClaim(store.incident, candidate, refs, missing_evidence=gaps)
        age = EvidenceGateRules().maximum_evidence_age
        stale = max(e.observed_to for e in store.records.values()) + age + timedelta(microseconds=1)
        expiry = max(e.expires_at for e in store.records.values())
        if not at < stale < min(e.expires_at for e in store.records.values()):
            raise ValueError("cannot isolate staleness")
        results[name] = dict(
            at_capture=await decide(store, claim, at),
            stale=await decide(store, claim, stale),
            expired=await decide(store, claim, expiry),
            trace_only=await decide(
                store, RootCauseEvidenceClaim(store.incident, candidate, refs[:1]), at
            ),
            unresolved_counter=await decide(
                store,
                RootCauseEvidenceClaim(
                    store.incident, candidate, refs[:1], counter_evidence_ids=refs[1:]
                ),
                at,
            ),
        )
    return dict(
        schema_version="checkout-gate-replay/1.0.0",
        archive_sha256=hashlib.sha256(raw).hexdigest(),
        windows=results,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    result = asyncio.run(replay(parser.parse_args().archive))
    encoded = (json.dumps(result, sort_keys=True, indent=2) + "\n").encode()
    if PUBLIC.exists():
        if encoded != PUBLIC.read_bytes():
            raise ValueError("gate replay drift")
        print("Verified checkout gate replay")
    else:
        with PUBLIC.open("xb") as f:
            f.write(encoded)
