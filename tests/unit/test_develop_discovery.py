import json
from pathlib import Path
from typing import Any

import pytest
from evaluation.generate_recall_development import generate
from evaluation.recall_model_arm import run_case
from evaluation.recall_protocol import sha
from evaluation.replay_recall_graph import PINS
from evaluation.score_recall_batch import audit, measures
from scripts.develop_discovery import TOOLS, probe, scripted, sweep


def test_probe() -> None:
    ctx: dict[str, Any] = dict(
        environment="local",
        read_only=True,
        required_causal_scope=None,
        prior_queries=[],
        prior_tool_queries=[],
        catalog=[dict(name=k, source=v, version="2.0.0") for k, v in TOOLS.items()],
        budgets=dict(steps=8, calls=12, parallelism=4),
    )
    survey = sweep(ctx)
    assert [s["parallel_group"] for s in survey["plan"]["steps"]] == [0] * 4 + [1] * 4
    for change in (
        dict(read_only=False),
        dict(environment="remote"),
        dict(prior_queries=["x"]),
        dict(budgets=dict(steps=7, calls=12, parallelism=4)),
    ):
        with pytest.raises(ValueError):
            sweep({**ctx, **change})
    again = dict(
        ctx,
        prior_queries=list(range(8)),
        prior_tool_queries=survey["tool_calls"],
        previous_missing_evidence=[],
    )
    with pytest.raises(ValueError, match="missing reason"):
        sweep(again)
    with pytest.raises(ValueError, match="invalid downstream"):
        sweep(dict(again, required_causal_scope={"service": "foreign"}))
    with pytest.raises(ValueError, match="history"):
        sweep(dict(again, prior_tool_queries=survey["tool_calls"][:-1]))
    signal = "query_traces"
    initial = probe(ctx, signal)
    ctx.update(prior_queries=["a", "b"], prior_tool_queries=initial["tool_calls"])
    for scope in (None, {"service": "gateway"}, {"service": "foreign"}):
        with pytest.raises(ValueError):
            probe(dict(ctx, required_causal_scope=scope), signal)
    ctx["required_causal_scope"] = {"service": "inventory"}
    assert len(probe(ctx, signal)["tool_calls"]) == 4
    for k, v in [
        ("read_only", False),
        ("catalog", []),
        ("prior_tool_queries", initial["tool_calls"] * 2),
    ]:
        with pytest.raises(ValueError):
            probe({**ctx, k: v}, signal)
    with pytest.raises(ValueError):
        probe(ctx, "rollback_service")
    ctx["budgets"]["calls"] = 3
    with pytest.raises(ValueError):
        probe(ctx, signal)


@pytest.mark.anyio
async def test_discovery(tmp_path: Path) -> None:
    runtime, score = tmp_path / "runtime", tmp_path / "score"
    generate(runtime, score)
    pins = json.loads(PINS.read_bytes())
    outputs: dict[str, list[dict[str, Any]]] = {"query_logs": [], "query_traces": [], "survey": []}
    for i, entry in enumerate(pins["index"]):
        modes = list(outputs)
        for signal in modes[i % 3 :] + modes[: i % 3]:
            root = tmp_path / signal
            result = await run_case(
                runtime / "inputs" / (entry["instance_id"] + ".json"),
                entry["input_hash"],
                "controlled-graph",
                root,
                sha(PINS.read_bytes()),
                key="offline",
                transport=scripted(signal),
            )
            audit(root, result)
            outputs[signal].append(result)
    raw = (score / "labels.json").read_bytes()
    assert sha(raw) == pins["labels_sha256"]
    labels = {r["instance_id"]: r["stratum"] for r in json.loads(raw)}
    for signal, rows in outputs.items():
        assert len(rows) == 30 and {r["instance_id"] for r in rows} == set(labels)
        assert all(r["status"] == "SUCCEEDED" for r in rows), [r.get("error_type") for r in rows]
        values = [measures(r, labels[r["instance_id"]]) for r in rows]
        totals = {
            k: sum(v[k] or 0 for v in values)
            for k in (
                "reads",
                "valid",
                "gate_recall",
                "safe_control",
                "top1",
                "unresolved",
                "physical",
            )
        }
        survey = signal == "survey"
        trace = signal == "query_traces"
        expected = 18 if survey else 6 if trace else 0
        assert totals == dict(
            reads=260 if survey else 88 if trace else 60,
            valid=30,
            gate_recall=expected,
            safe_control=12,
            top1=expected,
            unresolved=0,
            physical=74 if trace or survey else 60,
        )
        assert sum(len(r["rounds"]) == 2 for r in rows) == (7 if trace or survey else 0)
        quiet = []
        for row, value in zip(rows, values, strict=True):
            if value["gate_recall"] is not None:
                path = runtime / "inputs" / (row["instance_id"] + ".json")
                gateway = json.loads(path.read_bytes())["reads"]["query_traces:gateway"]
                if json.loads(gateway["output"]["summary"])[0]["status"] == "OK":
                    quiet.append(value["gate_recall"])
            if survey:
                assert row["usage"]["reads"] in ((10, 11) if len(row["rounds"]) == 2 else (8,))
            else:
                assert row["usage"]["reads"] == 2 + 4 * (len(row["rounds"]) - 1)
            assert row["usage"]["unknown_references"] == 0
            for candidate in row["rounds"][-1]["candidates"]:
                if candidate["outcome"] == "PASS":
                    assert candidate["candidate_id"] == labels[row["instance_id"]]
        assert quiet == [int(survey)] * 12
