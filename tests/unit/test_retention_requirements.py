"""New offline snapshots for the retention requirement checks."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from evaluation.generate_recall_development import ALERT, _observations, _series
from evaluation.observation_snapshot import write_snapshot
from evaluation.recall_model_arm import run_case
from evaluation.recall_protocol import sha
from evaluation.recall_script import respond
from evaluation.score_recall_batch import audit
from scripts.develop_discovery import scripted as survey
from scripts.develop_retention_probe import Gap, Need, inspect_trace, scripted


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("complete", Gap.OBSERVED),
        ("rebound", Gap.INCONCLUSIVE),
        ("unavailable", Gap.SOURCE),
        ("missing_allocations", Gap.FIELD),
        ("missing_cycle", Gap.FIELD),
        ("early", Gap.WINDOW),
        ("late", Gap.WINDOW),
        ("before_window", Gap.WINDOW),
        ("wrong_cycle", Gap.WINDOW),
        ("mismatch", Gap.INCONCLUSIVE),
    ],
)
async def test_graph_requirements(tmp_path: Path, case: str, expected: Gap) -> None:
    start = datetime(2026, 11, 9, 4, 3, 11, tzinfo=UTC)
    end = start + timedelta(minutes=5)
    identity = "instance-" + sha(("retention-requirements-v1/" + case).encode())[:16]
    reads = (
        _observations(start, 3900, "counter-evidence", None, 0)
        if case == "rebound"
        else _observations(start, 3900, "fault", "memory-leak", 0)
    )
    key = "query_traces:order"
    output = reads[key]["output"]
    records = json.loads(output["summary"])
    series = records[0]["memory"]["readings"]
    if case == "unavailable":
        reads[key] = dict(status="FAILED", error_code="CAPTURE_FAILED")
    elif case == "missing_allocations":
        del series[1]["allocations"]
    elif case == "missing_cycle":
        del series[2]["cycle"]
    elif case == "early":
        series[-1]["unix_second"] -= 1
    elif case == "late":
        series[-1]["unix_second"] += 1
    elif case == "before_window":
        series[0]["unix_second"] = int(start.timestamp()) - 1
    elif case == "wrong_cycle":
        series[3]["cycle"] += 1
    elif case == "mismatch":
        series[-1]["retained_bytes"] += 1
    output["summary"] = json.dumps(records, sort_keys=True, separators=(",", ":"))
    path = tmp_path / (identity + ".json")
    digest = write_snapshot(path, identity, start, end, reads, ALERT)
    checks: list[Gap] = []
    transport = scripted(int(start.timestamp()), int(end.timestamp()), checks)
    # Compare the exact same diagnosis request before and after the additional checks.
    reports = []

    def capture(request: httpx.Request) -> httpx.Response:
        response = transport.handle_request(request)
        body = json.loads(json.loads(request.content)["messages"][1]["content"])
        if "plan" not in body["output_schema"]["properties"]:
            original, checked = [
                json.loads(r.json()["choices"][0]["message"]["content"])
                for r in (respond(request), response)
            ]
            reports.append((original, checked))
        return response

    result = await run_case(
        path,
        digest,
        "controlled-graph",
        tmp_path,
        sha(b"retention-requirements-v1"),
        key="offline",
        transport=httpx.MockTransport(capture),
    )
    baseline = await run_case(
        path,
        digest,
        "controlled-graph",
        tmp_path / "baseline",
        sha(b"retention-requirements-v1"),
        key="offline",
        transport=survey("survey"),
    )
    audit(tmp_path / "baseline", baseline)
    assert baseline["status"] == "SUCCEEDED"
    passed = case in {"complete", "late", "before_window"}
    assert any(c["outcome"] == "PASS" for c in baseline["rounds"][-1]["candidates"]) == passed
    assert baseline["usage"]["reads"] == 11
    assert len(reports) == 2
    assert reports[0][0] == reports[0][1]
    original, checked = reports[-1]
    if case == "complete":
        assert original == checked
    else:
        assert checked["missing_evidence"][:-1] == original["missing_evidence"]
        assert expected.value in checked["missing_evidence"][-1]
        assert checked["missing_evidence"][-1].startswith("retention.v1 order ")
        for left, right in zip(original["candidates"], checked["candidates"], strict=True):
            assert right == dict(
                left, missing_evidence=[*left["missing_evidence"], checked["missing_evidence"][-1]]
            )
    if case in {"late", "before_window"}:
        assert original["candidates"][0]["missing_evidence"] == []
        assert result["rounds"][-1]["candidates"][0]["reasons"] == ["MISSING_EVIDENCE_DECLARED"]
    audit(tmp_path, result)
    assert result["status"] == "SUCCEEDED", result.get("error_type")
    assert checks == [expected]
    assert result["usage"]["reads"] == 9
    assert result["usage"]["unknown_references"] == 0
    first, last = result["rounds"]
    assert first["candidates"][0]["outcome"] == "FAIL"
    if expected == Gap.OBSERVED:
        assert last["candidates"][0]["outcome"] == "PASS"
    else:
        assert result["phase"] == "HUMAN_HANDOFF"
        assert last["missing_count"] >= 1
        assert all(c["outcome"] == "FAIL" for c in last["candidates"])
    assert not any(c["unresolved"] for r in (first, last) for c in r["candidates"])


def test_specific_field_and_window_without_echoing_untrusted_keys() -> None:
    rows = _series(datetime.fromtimestamp(0, UTC), 0, True, False)
    trace = dict(
        service="order",
        memory=dict(
            schema_id="retention.v1", service="order", limit_bytes=256_000_000, readings=rows
        ),
    )
    need = Need("case", "order", 240, 96_000_000, 3)
    rows[2]["untrusted payload"] = "untrusted payload"
    finding = inspect_trace(need, ("t", trace), 0, 300)
    assert finding.gap == Gap.FIELD and "untrusted" not in finding.describe(need, 0, 300)
    del rows[2]["untrusted payload"]
    del rows[1]["releases"]
    finding = inspect_trace(need, ("t", trace), 0, 300)
    assert finding.sample == 1 and finding.requirement == "releases"
    rows[1]["releases"] = 0
    rows[-1]["unix_second"] += 1
    finding = inspect_trace(need, ("t", trace), 0, 300)
    assert finding.gap == Gap.WINDOW and finding.sample == 5
    assert "window=[0,300] impact=240" in finding.describe(need, 0, 300)
