"""Fixed, local development schedule. Never retry a failed pair."""

import json
from pathlib import Path
from uuid import uuid4

from evaluation.run_live_diagnosis import ROOT
from evaluation.run_memory_development import capture

# Two workloads crossed with both arm orders.
SCHEDULE = ((5, False), (6, True), (6, False), (5, True))


def run(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=False)
    with (root / "plan.json").open("x", encoding="utf8") as stream:
        json.dump({"schema": "resident-development/1.0.0", "pairs": SCHEDULE}, stream)
    for index, (count, fault_first) in enumerate(SCHEDULE, 1):
        pair = root / f"pair-{index}"
        try:
            report = capture(pair, resident=True, requests=count, fault_first=fault_first)
        except Exception:
            # Continue only after the simulator has been verifiably restored.
            summary = pair / "summary.json"
            if not summary.exists():
                raise
            report = json.loads(summary.read_bytes())
            if (
                report.get("cleanup_exit"),
                report.get("restored_version"),
                report.get("after_cleanup"),
            ) != (0, "1.0.0", 200):
                raise
        print(
            index,
            report["run"],
            report.get("failure"),
            [report.get(arm, {}).get("outcome") for arm in ("control", "fault")],
            flush=True,
        )


if __name__ == "__main__":
    output = ROOT / "artifacts" / "recall-dev" / uuid4().hex
    print(output, flush=True)
    run(output)
