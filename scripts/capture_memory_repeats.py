"""Execute the opt-in simulator schedule once. Retain each attempt before proceeding."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from scripts.aligned_memory import measure

PLAN = Path("evaluation/recall_development/memory-repeat-plan.json")
ROOT = Path("artifacts/memory-repeats/v1")


def digest() -> str:
    return hashlib.sha256(PLAN.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def capture() -> None:
    plan = json.loads(PLAN.read_bytes())
    if digest() != "2dd4273582b333e45128e583506f5b9c41e16545b80ec53f5106387e6dc66ebf":
        raise ValueError("unexpected repeat plan")
    # The orchestrator itself postdates the pinned measurement implementation.
    subprocess.run(
        [
            "git",
            "diff",
            "--exit-code",
            plan["source"],
            "--",
            "src",
            "evaluation/*.py",
            "scripts/aligned_memory.py",
            "scripts/measure_allocator.py",
            "scripts/verify_common_checkout.py",
            "scripts/common_checkout.py",
            "scripts/select_observations.py",
            "tests/unit/test_http_intervals.py",
        ],
        check=True,
        timeout=30,
    )
    ROOT.mkdir(parents=True)
    (ROOT / "plan.sha256").write_text(digest(), encoding="ascii")
    for i in range(1, plan["rounds"] + 1):
        target = ROOT / str(i)
        target.mkdir()
        print("Starting round", i, flush=True)
        with (target / "capture.log").open("xb") as out:
            status = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "--no-cov",
                    "-q",
                    "-s",
                    "--tb=short",
                    "tests/unit/test_http_intervals.py",
                    "-k",
                    "local_common_checkout",
                ],
                env=dict(os.environ, AGENTOPS_INTERVAL_FAULT="local-aligned-memory"),
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=480,
            )
        (target / "exit").write_text(str(status.returncode), encoding="ascii")
        status.check_returncode()
        if Path("data/runtime/fault-state.json").exists():
            raise ValueError("unrestored simulator")
        archive = measure()
        (target / "controls.json").write_text(json.dumps(archive, sort_keys=True), encoding="utf8")
        print("Completed round", i, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--local-simulator", action="store_true", required=True)
    parser.parse_args()
    capture()
