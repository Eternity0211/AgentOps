"""Compare development hypotheses against the same bounded allocator and recorded spans."""

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from evaluation import resident_adapter
from evaluation.collect_recall_memory import acquire
from evaluation.memory_trace_adapter import MemoryTraceAdapter
from evaluation.resident_adapter import Resident, ResidentAdapter
from evaluation.resident_gate import ResidentRule, evaluate_resident
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from scripts.check_retention_reports import (
    INPUT,
    OUTPUT,
    proposals,
    review,
)
from scripts.check_retention_reports import (
    replay as replay_reports,
)

from agentops_incident_commander.domain import (
    ActorId,
    CorrelationId,
    EvidenceGateOutcome,
    IncidentId,
    Principal,
    Role,
    TenantId,
    WorkflowRunId,
)
from agentops_incident_commander.simulator.memory_fault import BoundedMemoryRetention
from agentops_incident_commander.workflows.diagnosis import DiagnosisReport


def emitted_spans(case: str, chunk: int) -> list[dict[str, Any]]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("retention-development")
    steps = 2 if case == "short" else 7
    capacity = 5 if case == "plateau" else 10
    allocator = BoundedMemoryRetention(chunk_bytes=chunk, limit_bytes=chunk * capacity)
    try:
        for index in range(steps):
            with tracer.start_as_current_span("observation"):
                if case == "release" and index == 6:
                    allocator.release(6)
                elif case in {"rebound", "masked"} and index == 4:
                    allocator.release()
                else:
                    allocator.retain()
            # Keep distinct real observation times on Windows clocks.
            time.sleep(0.005)
    finally:
        provider.shutdown()
    spans = []
    for index, span in enumerate(exporter.get_finished_spans()):
        if case in {"masked", "gap"} and index == 4:
            continue
        attrs = [
            {"key": k, "value": {"intValue" if type(v) is int else "stringValue": str(v)}}
            for k, v in (span.attributes or {}).items()
        ]
        spans.append({"endTimeUnixNano": str(span.end_time), "attributes": attrs})
    assert len(spans) == (6 if case in {"masked", "gap"} else steps)
    return spans


@pytest.mark.anyio
@pytest.mark.parametrize("chunk", [4096, 65536])
@pytest.mark.parametrize(
    "case", ["growth", "short", "release", "rebound", "plateau", "masked", "gap"]
)
async def test_allocator_controls(
    tmp_path: Path, case: str, chunk: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The identical favorable RSS fixture isolates trace-side refusal logic.
    first = Resident(namespace=1, pid=7, started=12, anonymous_bytes=1048576)
    last = first.model_copy(update={"anonymous_bytes": first.anonymous_bytes + chunk * 7})
    monkeypatch.setattr(resident_adapter, "_sample", Mock(side_effect=[first, last]))
    principal = Principal(ActorId("dev"), TenantId("local-evaluation"), frozenset({Role.OPERATOR}))
    journal: list[dict[str, Any]] = []
    scope = (
        tmp_path,
        IncidentId("incident-1"),
        principal,
        "order",
        WorkflowRunId("wf"),
        CorrelationId("corr"),
        journal.append,
    )
    store = await acquire(*scope, "query_metrics", ResidentAdapter())
    start = datetime.now(UTC)
    spans = emitted_spans(case, chunk)
    end = datetime.now(UTC)
    store = await acquire(*scope, "query_metrics", ResidentAdapter(), store)

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/search":
            return httpx.Response(200, json={"traces": [{"traceID": "1"}]})
        return httpx.Response(
            200,
            json={
                "batches": [
                    {
                        "resource": {
                            "attributes": [
                                {
                                    "key": "service.name",
                                    "value": {"stringValue": "agentops-simulator-order"},
                                }
                            ]
                        },
                        "scopeSpans": [{"spans": spans}],
                    }
                ]
            },
        )

    store = await acquire(
        *scope,
        "query_traces",
        MemoryTraceAdapter("query_traces", start, end, transport=httpx.MockTransport(serve)),
        store,
    )
    original = await evaluate_resident(store, principal)
    assert len(original.evaluated_evidence_ids) == 3
    assert (original.outcome == EvidenceGateOutcome.PASS) == (
        case in {"growth", "plateau", "masked", "gap"}
    ), original

    candidate = await evaluate_resident(store, principal, rule=ResidentRule.CONTINUOUS)
    assert candidate.evaluated_evidence_ids == original.evaluated_evidence_ids
    assert (candidate.outcome == EvidenceGateOutcome.PASS) == (case == "growth")
    reports = proposals(store)
    now = datetime.now(UTC)
    for key, report in reports.items():
        verdict = await review(store, report, now)
        if case == "growth" and key == "complete":
            assert verdict["gate"]["outcome"] == "PASS"
        else:
            assert verdict["refusals"] and verdict["gate"] is None
    if case == "growth":
        stale = await review(store, reports["complete"], now + timedelta(hours=1))
        assert stale["gate"] is None and "EVIDENCE_EXPIRED" in stale["refusals"]
        for reason in (
            "foreign_incident",
            "incomplete_support",
            "unsupported_scope",
            "candidate_gap",
        ):
            data = reports["complete"].model_dump(mode="json")
            proposed = data["candidates"][0]
            if reason == "foreign_incident":
                data["incident_id"] = "other"
            elif reason == "incomplete_support":
                proposed["supporting_evidence_ids"][0] = "unknown-metric"
            elif reason == "unsupported_scope":
                proposed["statement"] = "A deployment introduced a leak."
            else:
                proposed["missing_evidence"] = ["Missing source"]
            altered = DiagnosisReport.model_validate_json(json.dumps(data))
            assert reason in (await review(store, altered, now))["refusals"]


@pytest.mark.anyio
async def test_continuous_rule_against_published_development_arms() -> None:

    from evaluation.live_evidence import ExperimentEvidence
    from evaluation.resident_gate import replay_resident
    from evaluation.score_resident_cohort import replay
    from pydantic import TypeAdapter

    from agentops_incident_commander.domain import Evidence

    project = Path(__file__).resolve().parents[2]
    root = project / "artifacts/recall-dev/63387b2eda5343b6ae2b28da269047c0"
    if not root.exists():
        pytest.skip("private development artifacts unavailable")
    published = json.loads(
        (project / "evaluation/recall_development/resident-v1.json").read_bytes()
    )
    assert await replay(root) == published
    assert await replay_reports(root) == json.loads(OUTPUT.read_bytes())
    principal = Principal(
        ActorId("evaluation-operator"), TenantId("local-evaluation"), frozenset({Role.OPERATOR})
    )
    adapter = TypeAdapter(Evidence)
    for index, pair in enumerate(published["pairs"], 1):
        directory = root / f"pair-{index}"
        summary = json.loads((directory / "summary.json").read_bytes())
        for arm in ("control", "fault"):
            incident = summary[arm]["incident"]
            folder = directory / incident
            gate = json.loads((folder / "audit.jsonl").read_bytes().splitlines()[-1])
            at = datetime.fromisoformat(gate["at"])
            records = [
                adapter.validate_json(json.dumps(json.loads(p.read_bytes())[0]["evidence"]))
                for p in folder.glob("evidence-records*.json")
            ]
            store = ExperimentEvidence.restore(
                folder,
                records,
                principal=principal,
                incident=incident,
                workflow=gate["workflow"],
                batch=2,
                at=at,
            )
            result = await replay_resident(store, principal, at, rule=ResidentRule.CONTINUOUS)
            assert result.outcome.value == pair[arm]["outcome"]
            assert {ref.value for ref in result.evaluated_evidence_ids} == set(gate["evidence_ids"])


def test_retention_report_comparison() -> None:
    results = json.loads(OUTPUT.read_bytes())
    assert results["archive_sha256"] == hashlib.sha256(INPUT.read_bytes()).hexdigest()
    assert len(results["pairs"]) == 4
    for index, pair in enumerate(results["pairs"]):
        assert set(pair) == {"control", "fault"}
        for arm, cases in pair.items():
            assert set(cases) == {
                "complete",
                "omit_trace",
                "omit_before",
                "omit_after",
                "report_gap",
                "resolved",
                "unresolved",
            }
            for key, row in cases.items():
                passed = arm == "fault" and index > 0 and key == "complete"
                baseline = arm == "fault" and key not in ("omit_trace", "unresolved")
                assert row["baseline"] == ("PASS" if baseline else "FAIL")
                assert row["checked"] == ("PASS" if passed else "WITHHELD")
                assert bool(row["refusals"]) != passed
            assert "unverified_resolution" in cases["resolved"]["refusals"]
            assert "unresolved_counter" in cases["unresolved"]["refusals"]
