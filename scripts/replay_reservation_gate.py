"""Historical local Redis evidence replay. No provider or recovery access."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from evaluation.autonomous_diagnosis import JournalAudit
from evaluation.live_evidence import ExperimentEvidence
from evaluation.live_gateway import VERSION, LocalReadAdapter, local_definitions
from pydantic import TypeAdapter

from agentops_incident_commander.application import ToolCallRequest, ToolGateway
from agentops_incident_commander.domain import (
    CausationId,
    CorrelationId,
    Evidence,
    EvidenceGateRules,
    IncidentId,
    RootCauseEvidenceClaim,
    ToolCallId,
    ToolRegistry,
    WorkflowRunId,
    validate_evidence_content,
)
from scripts.develop_dependency_intervals import DependencyAdapter, ReservationAdapter, Row
from scripts.develop_http_intervals import Window
from scripts.replay_checkout_gate import PRINCIPAL, decide

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "evaluation/recall_development/reservation-gate.json"
WINDOWS = {"conflict": ("16:54:45", 52), "timeout": ("16:55:51", 56), "mixed": ("16:55:51", 118)}
FILES = ("audit.json", "evidence-records.json")
SOURCES = ("metrics", "logs", "traces")


class ReservationObservations(ReservationAdapter):
    """Keep contradictory observations for the Gate without deciding a cause."""

    def project_results(self, rows: list[str]) -> Row:
        return self.observations(rows, "reservation-observations/1.0.0")


def interval(name: str) -> Window:
    stamp, seconds = WINDOWS[name]
    end = datetime.fromisoformat("2026-12-27T" + stamp + "+00:00")
    return Window("inventory", end - timedelta(seconds=seconds), end)


async def capture(root: Path, w: Window) -> None:
    if w.end > datetime.now(UTC):
        raise ValueError("future interval")
    root.mkdir(parents=True)
    run = uuid4().hex
    incident = IncidentId("reservation-" + run)
    wf = WorkflowRunId("wf-" + run)
    events: list[Row] = []
    outputs: dict[str, Row] = {}
    observations = []
    specs = {}
    for source in SOURCES:
        tool = "query_" + source
        adapter: LocalReadAdapter
        if source == "traces":
            adapter = ReservationObservations(w, outputs["metrics"], outputs["logs"])
        else:
            adapter = DependencyAdapter(tool, w.start, w.end)
        definition = next(d for d in local_definitions() if d.name == tool)
        gateway = ToolGateway(
            ToolRegistry((definition,)),
            {definition.identity: adapter},
            JournalAudit(events.append),
            audit_id_factory=lambda: "audit-" + uuid4().hex,
        )
        call = ToolCallId("call-" + uuid4().hex)
        result = await gateway.invoke_diagnosis(
            ToolCallRequest(
                call,
                tool,
                VERSION,
                incident,
                wf,
                PRINCIPAL,
                CorrelationId("corr-" + run),
                CausationId(wf.value),
                '{"service":"inventory"}',
            )
        )
        output = dict(result.result())
        outputs[source] = output
        eid = "evidence-" + call.value
        observations.append(dict(id=eid, source=source, summary=output["summary"]))
        specs[eid] = dict(
            **json.loads(output["provenance"]),
            call_id=call.value,
            records_seen=output["records_seen"],
            complete_window=output["complete_window"],
        )
    store = ExperimentEvidence(
        root,
        incident.value,
        observations,
        observed_from=w.start,
        observed_to=w.end,
        provenance_by_id=specs,
        workflow=wf.value,
    )
    if len(store.records) != 3:
        raise ValueError("incomplete evidence")
    with (root / "audit.json").open("x", encoding="utf-8") as stream:
        json.dump(dict(events=events, ids=list(specs)), stream, sort_keys=True)


def pins(root: Path) -> dict[str, str]:
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in FILES}


def restore(
    root: Path, w: Window, expected: dict[str, str]
) -> tuple[ExperimentEvidence, datetime, list[str]]:
    if pins(root) != expected:
        raise ValueError("archive drift")
    audit = json.loads((root / "audit.json").read_bytes())
    adapter = TypeAdapter(Evidence)
    records = [
        adapter.validate_json(json.dumps(row["evidence"]))
        for row in json.loads((root / "evidence-records.json").read_bytes())
    ]
    if len(records) != 3 or [e.id.value for e in records] != audit["ids"]:
        raise ValueError("unbound references")
    if [(r["call_id"], r["event_type"], bool(r["result_hash"])) for r in audit["events"]] != [
        (e.lineage.tool_call_id.value, event, success)
        for e in records
        for event, success in (("tool.call_started", False), ("tool.call_succeeded", True))
    ]:
        raise ValueError("gateway audit mismatch")
    at = max(e.collected_at for e in records)
    store = ExperimentEvidence.restore(
        root,
        records,
        principal=PRINCIPAL,
        incident=records[0].incident_id.value,
        workflow=records[0].lineage.workflow_run_id.value,
        batch=0,
        at=at,
    )
    outputs = []
    for e, source in zip(records, SOURCES, strict=True):
        artifact = store.storage.retrieve(
            e.artifact_id, incident_id=store.incident, principal=PRINCIPAL, at=at
        )
        validate_evidence_content(e, artifact, at=at)
        payload = json.loads(artifact.content)
        spec = json.loads(payload["provenance"])
        if (
            e.tool_name != "query_" + source
            or e.observed_from != w.start
            or e.observed_to != w.end
            or spec.pop("call_id") != e.lineage.tool_call_id.value
            or e.id.value != "evidence-" + e.lineage.tool_call_id.value
        ):
            raise ValueError("unbound interval")
        count = spec.pop("records_seen")
        complete = spec.pop("complete_window")
        outputs.append(
            dict(
                source=source,
                summary=payload["summary"],
                records_seen=count,
                complete_window=complete,
                provenance=json.dumps(spec, sort_keys=True),
            )
        )
    metrics, logs, traces = outputs
    rows: list[str] = json.loads(traces["summary"])
    if traces != ReservationObservations(w, metrics, logs).project_results(rows):
        raise ValueError("trace binding mismatch")
    return store, at, rows


def timeout_claim(
    store: ExperimentEvidence, at: datetime, *, include_trace: bool = True
) -> RootCauseEvidenceClaim:
    refs = tuple(store.records)
    candidate = "inventory-redis-reservation-timeout"
    if not include_trace or len(refs) == 2:
        return RootCauseEvidenceClaim(
            store.incident,
            candidate,
            refs[:2],
            missing_evidence=("Linked Redis timeout span required",),
        )
    if len(refs) != 3 or [e.tool_name for e in store.records.values()] != [
        "query_" + s for s in SOURCES
    ]:
        raise ValueError("unexpected reservation references")
    trace = store.records[refs[2]]
    artifact = store.storage.retrieve(
        trace.artifact_id, incident_id=store.incident, principal=PRINCIPAL, at=at
    )
    validate_evidence_content(trace, artifact, at=at)
    rows = json.loads(json.loads(artifact.content)["summary"])
    if not rows or set(rows) != {"redis_timeout"}:
        return RootCauseEvidenceClaim(
            store.incident, candidate, refs[:2], counter_evidence_ids=refs[2:]
        )
    return RootCauseEvidenceClaim(store.incident, candidate, refs)


async def evaluate(root: Path, name: str, expected: dict[str, str]) -> Row:
    w = interval(name)
    store, at, rows = restore(root, w, expected)
    claim = timeout_claim(store, at)
    stale = w.end + EvidenceGateRules().maximum_evidence_age + timedelta(microseconds=1)
    expiry = min(e.expires_at for e in store.records.values())
    if not at < stale < expiry:
        raise ValueError("cannot isolate evidence age")
    missing = timeout_claim(store, at, include_trace=False)
    # Diagnostic ablation only. Never treat this as a validated timeout.
    unchecked = RootCauseEvidenceClaim(store.incident, claim.candidate_id, tuple(store.records)[:2])
    return dict(
        start=w.start.isoformat(),
        end=w.end.isoformat(),
        sha256=expected,
        timeouts=rows.count("redis_timeout"),
        conflicts=rows.count("reservation_conflict"),
        decisions=dict(
            at_capture=await decide(store, claim, at),
            missing_trace=await decide(store, missing, at),
            stale=await decide(store, claim, stale),
            expired=await decide(store, claim, expiry),
            undeclared_gap_control=await decide(store, unchecked, at),
        ),
    )


async def replay(base: Path, manifest: Row | None = None) -> Row:
    results = {}
    for name in WINDOWS:
        root = base / name
        expected = pins(root) if manifest is None else manifest["windows"][name]["sha256"]
        results[name] = await evaluate(root, name, expected)
    return dict(schema_version="reservation-gate-development/1.0.0", windows=results)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--capture", action="store_true")
    args = parser.parse_args()
    if args.capture:
        if args.archive.exists():
            raise ValueError("fresh archive required")
        for key in WINDOWS:
            asyncio.run(capture(args.archive / key, interval(key)))
        report = asyncio.run(replay(args.archive))
        with (args.archive / "summary.json").open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2, sort_keys=True)
    else:
        published = json.loads(PUBLIC.read_bytes())
        if asyncio.run(replay(args.archive, published)) != published:
            raise ValueError("gate replay drift")
        print("Verified reservation Gate decisions")
