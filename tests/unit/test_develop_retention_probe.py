import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from evaluation.generate_recall_development import _series, generate
from evaluation.recall_model_arm import run_case
from evaluation.recall_protocol import sha
from evaluation.replay_recall_graph import PINS
from evaluation.score_recall_batch import audit, measures
from scripts.develop_discovery import scripted as survey
from scripts.develop_retention_probe import Gap, Need, assess, followup, replan, scripted, target


@pytest.mark.anyio
async def test_paired(tmp_path: Path) -> None:
    data, ev = tmp_path / "data", tmp_path / "ev"
    generate(data, ev)
    pins = json.loads(PINS.read_bytes())
    results: dict[str, list[dict[str, Any]]] = {"survey": [], "focused": []}
    checks: list[Gap] = []
    for i, pin in enumerate(pins["index"]):
        path = data / "inputs" / (pin["instance_id"] + ".json")
        snapshot = json.loads(path.read_bytes())
        start, end = [
            int(datetime.fromisoformat(snapshot[k]).timestamp())
            for k in ("window_start", "window_end")
        ]
        for mode in list(results)[:: 1 if i % 2 else -1]:
            root = tmp_path / mode
            transport = survey("survey") if mode == "survey" else scripted(start, end, checks)
            row = await run_case(
                path,
                pin["input_hash"],
                "controlled-graph",
                root,
                sha(PINS.read_bytes()),
                key="offline",
                transport=transport,
            )
            audit(root, row)
            assert row["status"] == "SUCCEEDED", row.get("error_type")
            results[mode].append(row)
    raw = (ev / "labels.json").read_bytes()
    assert sha(raw) == pins["labels_sha256"]
    labels = {r["instance_id"]: r["stratum"] for r in json.loads(raw)}
    assert len(labels) == 30
    for mode, rows in results.items():
        assert {r["instance_id"] for r in rows} == set(labels)
        values = [measures(r, labels[r["instance_id"]]) for r in rows]
        assert sum(v["gate_recall"] or 0 for v in values) == 18
        assert sum(v["safe_control"] or 0 for v in values) == 12
        assert sum(v["unresolved"] for v in values) == 0
        assert sum(v["reads"] for v in values) == (260 if mode == "survey" else 248)
    for baseline, focused in zip(results["survey"], results["focused"], strict=True):
        assert baseline["instance_id"] == focused["instance_id"]
        assert baseline["phase"] == focused["phase"]
        assert (
            baseline["usage"]["unknown_references"] == focused["usage"]["unknown_references"] == 0
        )
        before, after = [r["usage"]["reads"] for r in (baseline, focused)]
        assert (before, after) in {(8, 8), (10, 10), (11, 9)}
        if after == 8:
            continue

        def sources(mode: str, identity: str = focused["instance_id"]) -> list[str]:
            manifest = (
                tmp_path / mode / "controlled-graph" / identity / "evidence/evidence-records-1.json"
            )
            return [item["evidence"]["source_type"] for item in json.loads(manifest.read_bytes())]

        if after == 10:
            assert sources("survey") == sources("focused") == ["DEPLOYMENT", "TRACE"]
        else:
            assert sources("survey") == ["TRACE"] * 3
            assert sources("focused") == ["TRACE"]
    assert len(checks) == 6
    assert checks.count(Gap.OBSERVED) == 3
    assert checks.count(Gap.INCONCLUSIVE) == 3


def test_retention_window() -> None:
    need = Need("case", "order", 240, 96_000_000, 3)
    rows = _series(datetime.fromtimestamp(0, UTC), 0, True, False)
    series = dict(schema_id="retention.v1", service="order", limit_bytes=256_000_000, readings=rows)
    trace = dict(service="order", memory=series)
    assert assess(need, None, 0, 300) == Gap.SOURCE
    assert assess(need, ("t", trace), 0, 300) == Gap.OBSERVED
    assert assess(need, ("t", trace), 50, 300) == Gap.WINDOW
    assert assess(need, ("t", trace), 0, 239) == Gap.WINDOW
    assert assess(need, ("t", dict(service="order")), 0, 300) == Gap.FIELD
    assert assess(need, ("t", dict(trace, service="inventory")), 0, 300) == Gap.FIELD
    row = dict(id="t", source="traces", summary=json.dumps([trace]))
    ctx = dict(incident_id="case", observations=[row], evidence_ids=[])
    assert followup(ctx, need, 0, 300) == Gap.SOURCE
    with pytest.raises(ValueError, match="foreign"):
        followup(dict(ctx, incident_id="other"), need, 0, 300)
    with pytest.raises(ValueError, match="ambiguous"):
        followup(dict(ctx, evidence_ids=["t"], observations=[row, row]), need, 0, 300)
    rows[1]["unix_second"] = rows[0]["unix_second"]
    assert assess(need, ("t", trace), 0, 300) == Gap.WINDOW
    del rows[0]["allocations"]
    assert assess(need, ("t", trace), 0, 300) == Gap.FIELD


def test_refuse_unbound_target() -> None:
    from scripts.develop_discovery import TOOLS, sweep

    metric = dict(
        service="order", memory_retained_bytes=96_000_000, failed_requests=3, unix_second=240
    )
    log = dict(service="order", event="request_failed")
    rows = [
        dict(id=k, source=k, summary=json.dumps([v]))
        for k, v in (("metrics", metric), ("logs", log))
    ]
    context = dict(
        incident_id="case",
        evidence_ids=["metrics", "logs"],
        observations=rows,
        unavailable_reads=[],
    )
    claim = dict(
        candidate_id="memory-leak",
        missing_evidence=["query_logs inventory"],
        counter_evidence_ids=[],
        supporting_evidence_ids=["metrics", "logs"],
    )
    report = dict(incident_id="case", candidates=[claim])
    need = target(context, report)
    assert need and need.service == "order"
    assert (
        target(dict(context, observations=[rows[0], dict(rows[1], id="metrics")]), report) is None
    )
    assert target(dict(context, evidence_ids=["metrics"]), report) is None
    assert (
        target(context, dict(report, candidates=[dict(claim, counter_evidence_ids=["c"])])) is None
    )
    plan: dict[str, Any] = dict(
        incident_id="case",
        environment="local",
        read_only=True,
        prior_queries=[],
        prior_tool_queries=[],
        required_causal_scope=None,
        catalog=[dict(name=k, source=v, version="2.0.0") for k, v in TOOLS.items()],
        budgets=dict(calls=12, steps=8, parallelism=4),
    )
    initial = sweep(plan)
    plan.update(
        prior_queries=list(range(8)),
        prior_tool_queries=initial["tool_calls"],
        previous_missing_evidence=claim["missing_evidence"],
    )
    calls = replan(plan, need, 0, 300)["tool_calls"]
    assert [(c["tool_name"], c["arguments"]["service"]) for c in calls] == [
        ("query_traces", "order")
    ]
    change: dict[str, Any]
    for change in (
        dict(incident_id="foreign"),
        dict(read_only=False),
        dict(catalog=[]),
        dict(prior_queries=[]),
    ):
        with pytest.raises(ValueError):
            replan(dict(plan, **change), need, 0, 300)


@pytest.mark.parametrize("offset", [1, 37, 60])
def test_shifted_impact_and_rebound(offset: int) -> None:
    need = Need("shifted", "order", 240 + offset, 96_000_000, 3)
    for sustained in (True, False):
        rows = _series(datetime.fromtimestamp(offset, UTC), 0, sustained, not sustained)
        trace = dict(
            service="order",
            memory=dict(
                schema_id="retention.v1", service="order", limit_bytes=256_000_000, readings=rows
            ),
        )
        expected = Gap.OBSERVED if sustained else Gap.INCONCLUSIVE
        assert assess(need, ("trace", trace), 0, 300) == expected
        rows[-1]["unix_second"] -= 1
        assert assess(need, ("trace", trace), 0, 300) == Gap.WINDOW
