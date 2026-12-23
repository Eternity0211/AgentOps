import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from evaluation.freeze_lab_holdout_v2 import FAULT_TARGETS
from evaluation.generate_recall_development import ALERT, _observations, generate
from evaluation.observation_snapshot import write_snapshot
from evaluation.recall_model_arm import run_case
from evaluation.recall_protocol import sha
from evaluation.replay_recall_graph import PINS
from evaluation.score_recall_batch import audit
from scripts.develop_discovery import scripted
from scripts.develop_signal_pairs import SIGNALS, checked_report, paired_transport, requirement

CASES = (
    "aligned",
    "missing_time",
    "skew",
    "stale",
    "no_events",
    "wrong_status",
    "foreign",
    "missing_metric",
)


@pytest.mark.anyio
@pytest.mark.parametrize("cause", sorted(set(FAULT_TARGETS) - {"memory-leak"}))
async def test_paired(cause: str, tmp_path: Path) -> None:
    assert cause in SIGNALS
    start = datetime(2026, 11, 11, 5, 11, 13, tzinfo=UTC)
    end = start + timedelta(minutes=5)
    service = FAULT_TARGETS[cause]
    for i, case in enumerate(CASES):
        identity = "instance-" + sha(f"signal-pair.v1/{cause}/{case}".encode())[:16]
        reads = _observations(start, 4010, "fault", cause, 0)
        metric = reads[f"query_metrics:{service}"]["output"]
        log = reads[f"query_logs:{service}"]["output"]
        metric_row, log_row = [json.loads(r["summary"])[0] for r in (metric, log)]
        metric_row["unix_second"] = log_row["unix_second"] = int(start.timestamp()) + 240
        if case == "missing_time":
            del log_row["unix_second"]
        elif case == "skew":
            log_row["unix_second"] += 1
        elif case == "stale":
            metric_row["unix_second"] = log_row["unix_second"] = int(start.timestamp()) - 1
        elif case == "no_events":
            log_row["occurrences"] = 0
        elif case == "wrong_status":
            log_row["status"] = 200
        elif case == "foreign":
            log_row["service"] = "gateway"
        elif case == "missing_metric":
            del metric_row[SIGNALS[cause].metric]
        for output, record in ((metric, metric_row), (log, log_row)):
            output["summary"] = json.dumps([record], sort_keys=True, separators=(",", ":"))
        path = tmp_path / (identity + ".json")
        digest = write_snapshot(path, identity, start, end, reads, ALERT)
        for checked in (bool(i % 2), not bool(i % 2)):
            transport = (
                paired_transport(int(start.timestamp()), int(end.timestamp()))
                if checked
                else scripted("survey")
            )
            root = tmp_path / ("checked" if checked else "baseline")
            result = await run_case(
                path,
                digest,
                "controlled-graph",
                root,
                sha(b"signal-pair.v1"),
                key="offline",
                transport=transport,
            )
            audit(root, result)
            assert result["status"] == "SUCCEEDED", (case, checked, result.get("error_type"))
            assert result["usage"]["unknown_references"] == 0
            assert all(not c["unresolved"] for r in result["rounds"] for c in r["candidates"])
            last = result["rounds"][-1]
            passing = [c["candidate_id"] for c in last["candidates"] if c["outcome"] == "PASS"]
            expected = case == "aligned" or (
                not checked and case not in ("foreign", "missing_metric")
            )
            assert passing == ([cause] if expected else []), (case, checked)
            if not expected:
                assert result["phase"] == "HUMAN_HANDOFF"
                assert not last["candidates"] and last["missing_count"] > 0


def test_references() -> None:
    claim = dict(
        candidate_id="http-500",
        supporting_evidence_ids=["m", "l"],
        counter_evidence_ids=[],
        missing_evidence=[],
    )
    metric = dict(service="order", unix_second=100, error_rate=0.1)
    log = dict(
        service="order",
        unix_second=100,
        event="unhandled_request_failure",
        status=500,
        occurrences=2,
    )
    rows = [
        dict(id=k, source=s, summary=json.dumps([r]))
        for k, s, r in (("m", "metrics", metric), ("l", "logs", log))
    ]
    ctx: dict[str, Any] = dict(incident_id="case", observations=rows, evidence_ids=["m", "l"])
    assert requirement(ctx, claim, 100, 100) is None
    assert requirement(dict(ctx, evidence_ids=["l"]), claim, 100, 100)
    assert requirement(dict(ctx, observations=[*rows, rows[0]]), claim, 100, 100)
    assert requirement(ctx, dict(claim, counter_evidence_ids=["m"]), 100, 100)
    with pytest.raises(ValueError, match="foreign"):
        checked_report(ctx, dict(incident_id="other"), 100, 100)
    with pytest.raises(ValueError, match="unsupported"):
        checked_report(
            ctx,
            dict(incident_id="case", candidates=[dict(claim, counter_evidence_ids=["c"])]),
            100,
            100,
        )
    for value in (True, 1.2, "untrusted", 0.05):
        rows[0]["summary"] = json.dumps([dict(metric, error_rate=value)])
        assert requirement(ctx, claim, 100, 100) == "metrics.error_rate"


def test_original_development_coverage(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    generate(runtime, tmp_path / "scorer")
    index = json.loads(PINS.read_bytes())["index"]
    assert len(index) == 30
    totals = {"query_logs": 0, "query_metrics": 0}
    stamped = dict(totals)
    for pin in index:
        raw = (runtime / "inputs" / (pin["instance_id"] + ".json")).read_bytes()
        assert sha(raw) == pin["input_hash"]
        for key, read in json.loads(raw)["reads"].items():
            tool, service = key.split(":")
            if tool not in totals or service == "gateway" or read["status"] != "SUCCEEDED":
                continue
            totals[tool] += 1
            rows = json.loads(read["output"]["summary"])
            stamped[tool] += int(len(rows) == 1 and type(rows[0].get("unix_second")) is int)
    assert totals == {"query_logs": 81, "query_metrics": 81}
    assert stamped == {"query_logs": 0, "query_metrics": 27}
