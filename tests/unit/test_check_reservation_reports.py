import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from evaluation.live_evidence import ExperimentEvidence
from scripts.check_reservation_reports import OUTPUT, proposals, replay, review
from scripts.replay_reservation_gate import PUBLIC, ROOT, SOURCES

from agentops_incident_commander.workflows.diagnosis import DiagnosisReport


def test_public_comparison() -> None:
    data = json.loads(OUTPUT.read_bytes())
    assert data["archive_sha256"] == hashlib.sha256(PUBLIC.read_bytes()).hexdigest()
    assert set(data["windows"]) == {"timeout", "conflict", "mixed"}
    for name, window in data["windows"].items():
        cases = window["cases"]
        assert set(cases) == {
            "all_support",
            "omit_trace",
            "omit_logs",
            "omit_metrics",
            "resolved",
            "unresolved",
            "report_gap",
        }
        for key, row in cases.items():
            assert row["baseline"] == ("FAIL" if key == "unresolved" else "PASS")
            accepted = name == "timeout" and key == "all_support"
            assert row["checked"] == ("PASS" if accepted else "WITHHELD")
            assert bool(row["refusals"]) != accepted
        assert "unverified_resolution" in cases["resolved"]["refusals"]
        if name == "timeout":
            assert window["stale"]["gate"]["reasons"] == ["EVIDENCE_STALE"]
        else:
            assert "conflicting_reservation" in cases["all_support"]["refusals"]


@pytest.mark.anyio
async def test_sealed_replay() -> None:
    for path in (ROOT / "artifacts/reservation-gate").glob("*/summary.json"):
        if json.loads(path.read_bytes()) == json.loads(PUBLIC.read_bytes()):
            assert await replay(path.parent) == json.loads(OUTPUT.read_bytes())
            return
    pytest.skip("requires sealed reservation capture")


@pytest.mark.anyio
@pytest.mark.parametrize("conflict", [False, True])
async def test_report_scope_and_references(tmp_path: Path, conflict: bool) -> None:
    at = datetime(2026, 12, 1, tzinfo=UTC)
    rows = ["redis_timeout"]
    if conflict:
        rows.append("reservation_conflict")
    store = ExperimentEvidence(
        tmp_path,
        "reservation-test",
        [
            dict(
                id="ref-" + s,
                source=s,
                summary=json.dumps(rows) if s == "traces" else "reservation error",
            )
            for s in SOURCES
        ],
        observed_from=at - timedelta(seconds=30),
        observed_to=at,
        at=at,
        provenance_by_id={"ref-" + s: dict(tool="query_" + s, records_seen=1) for s in SOURCES},
    )
    store.observations[-1]["summary"] = '["redis_timeout"]'
    reports = proposals(store)
    for name, report in reports.items():
        result = await review(store, report, at)
        if not conflict and name == "all_support":
            assert result["gate"]["outcome"] == "PASS"
        else:
            assert result["refusals"] and result["gate"] is None
    original = reports["all_support"]
    for reason in (
        "foreign_incident",
        "unknown_reference",
        "candidate_gap",
        "unsupported_scope",
        "multiple",
    ):
        data = original.model_dump(mode="json")
        candidate = data["candidates"][0]
        if reason == "foreign_incident":
            data["incident_id"] = "other"
        elif reason == "unknown_reference":
            candidate["supporting_evidence_ids"][-1] = "other-trace"
        elif reason == "candidate_gap":
            candidate["missing_evidence"] = ["Missing trace"]
        elif reason == "multiple":
            data["candidates"].append(dict(candidate, rank=2, candidate_id="second"))
        else:
            candidate["statement"] = "A different hypothesis"
        altered = DiagnosisReport.model_validate_json(json.dumps(data))
        checked = await review(store, altered, at)
        assert checked["gate"] is None
        assert ("unsupported_scope" if reason == "multiple" else reason) in checked["refusals"]
    store.records.popitem()
    assert "incomplete_archive" in (await review(store, original, at))["refusals"]
