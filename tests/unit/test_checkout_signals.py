import json
from pathlib import Path
from typing import Any

import pytest
from evaluation.recall_protocol import encode, sha
from evaluation.recall_script import diagnose
from scripts.develop_checkout_signals import checked
from scripts.run_checkout_signals import ALERT, CAUSES, PUBLIC, VARIANTS, generate, run


@pytest.mark.anyio
async def test_replay(tmp_path: Path) -> None:
    result = await run(tmp_path)
    assert encode(result) == PUBLIC.read_bytes()
    for mode, groups in result["metrics"].items():
        assert groups["aligned"]["correct_pass"] == 5
        for variant, group in groups.items():
            assert group["attempts"] == 5 and group["reads"] == 40
            assert group["unresolved"] == group["unknown"] == group["failed"] == 0
            if variant != "aligned":
                assert group["safe_handoff"] == (5 if mode == "path" else 0)
                assert group["unsupported_pass"] == (0 if mode == "path" else 5)


def test_isolation_and_citations(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    with pytest.raises(ValueError, match="separate"):
        generate(runtime, runtime / "answers")
    index = generate(runtime, tmp_path / "scorer")
    assert len(index) == len(set(index)) == 20
    valid = 0
    for identity, digest in index:
        raw = (runtime / (identity + ".json")).read_bytes()
        assert sha(raw) == digest
        assert not any(
            name.encode() in raw
            for name in (*CAUSES, *VARIANTS, "expected_root_cause", "ground_truth", "labels.json")
        )
        snapshot = json.loads(raw)
        assert snapshot["alert"] == ALERT
        observations = []
        for key, item in snapshot["reads"].items():
            tool, service = key.split(":")
            if (tool == "query_traces" and service == "gateway") or (
                tool in ("query_metrics", "query_logs") and service != "gateway"
            ):
                observations.append(
                    dict(
                        id=key,
                        source=tool.removeprefix("query_"),
                        summary=item["output"]["summary"],
                    )
                )
        ctx: dict[str, Any] = dict(
            incident_id=identity,
            observations=observations,
            evidence_ids=[o["id"] for o in observations],
            unavailable_reads=[],
        )
        report = diagnose(ctx)
        result = checked(ctx, report, 0, 2**32)
        if result["candidates"]:
            valid += 1
            assert "query_traces:gateway" in result["candidates"][0]["supporting_evidence_ids"]
            with pytest.raises(ValueError, match="incident"):
                checked(dict(ctx, incident_id="foreign"), report, 0, 2**32)
            for altered in (
                dict(ctx, observations=observations + observations[:1]),
                dict(
                    ctx,
                    evidence_ids=[i for i in ctx["evidence_ids"] if i != "query_traces:gateway"],
                ),
                dict(ctx, unavailable_reads=["x"]),
            ):
                assert checked(altered, report, 0, 2**32)["disposition"] == "HUMAN_HANDOFF"
    assert valid == 5
