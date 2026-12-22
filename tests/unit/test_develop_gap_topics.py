import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from evaluation.autonomous_diagnosis import investigate
from evaluation.generate_recall_development import ALERT, _observations
from evaluation.live_gateway import local_definitions
from evaluation.observation_snapshot import SnapshotReadAdapter
from evaluation.recall_script import respond
from evaluation.structured_model import ModelPurpose
from scripts.develop_gap_topics import GapRecorder, topics


def test_counts() -> None:
    assert topics(()) == {}
    assert topics(
        (
            "error_rate metrics",
            "LOGS",
            "Logs",
            "trace and logs",
            "dialog",
            "post-GC samples",
            "配置",
            "deployment",
            "configuration",
            "topology",
            "trace",
        )
    ) == dict(
        METRICS=1,
        LOGS=2,
        MIXED=1,
        UNKNOWN=2,
        RETENTION=1,
        DEPLOYMENT=1,
        CONFIGURATION=1,
        TOPOLOGY=1,
        TRACES=1,
    )


def test_no_text(tmp_path: Path) -> None:
    marker = "private-marker"

    def handler(request: httpx.Request) -> httpx.Response:
        response = respond(request).json()
        message = response["choices"][0]["message"]
        raw = json.loads(message["content"])
        raw["missing_evidence"] = [f"Need logs for {marker}", "unclassified request"]
        message["content"] = json.dumps(raw)
        return httpx.Response(200, json=response)

    recorder = GapRecorder(tmp_path, httpx.MockTransport(handler))
    recorder.invoke(
        ModelPurpose.DIAGNOSE, dict(incident_id="dev", observations=[], evidence_ids=[])
    )
    path = tmp_path / "events.jsonl"
    before = path.read_bytes()
    assert marker.encode() not in before
    event = recorder.events[-1]
    assert event["missing_topics"] == {"LOGS": 1, "UNKNOWN": 1}
    assert marker in recorder.reports[0].missing_evidence[0]
    for change in (dict(round=2), dict(report_hash="bad"), dict(missing_count=0)):
        with pytest.raises(ValueError):
            recorder.record({**event, **change})
    assert path.read_bytes() == before


@pytest.mark.anyio
@pytest.mark.parametrize("role", ["fault", "counter-evidence"])
async def test_replan(tmp_path: Path, role: str) -> None:
    start = datetime(2026, 11, 1, tzinfo=UTC)
    end = start + timedelta(minutes=5)
    reads = _observations(
        start,
        4492,
        "fault" if role == "fault" else "counter-evidence",
        "memory-leak" if role == "fault" else None,
        2,
    )
    recorder = GapRecorder(tmp_path, httpx.MockTransport(respond))
    state, services = await investigate(
        recorder,
        "dev-topics",
        ALERT,
        tmp_path / "evidence",
        start,
        end,
        recorder.record,
        adapters={d.identity: SnapshotReadAdapter(d.name, reads) for d in local_definitions()},
        evaluation_at=end + timedelta(seconds=1),
        allow_incomplete_reads=True,
    )
    events = [e for e in recorder.events if e.get("kind") == "validated-diagnosis"]
    assert [e["round"] for e in events] == [1, 2]
    first = events[0]
    assert first["missing_topics"] == {}
    assert first["candidates"][0]["missing_topics"] == {"RETENTION": 1}
    assert recorder.reports[0].evidence_gate_claim("memory-leak").missing_evidence
    assert state.budgets.used_tool_calls == 8
    if role == "fault":
        assert events[1]["candidates"][0]["missing_topics"] == {}
        assert services.gates[0].outcome.value == "PASS"
    else:
        assert state.phase.value == "HUMAN_HANDOFF" and not services.gates
    with pytest.raises(ValueError, match="candidate"):
        recorder.record({**events[-1], "candidates": [dict(events[0]["candidates"][0], rank=99)]})
