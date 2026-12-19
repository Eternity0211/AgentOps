"""Publish and enforce the one-time synthetic retrieval comparison contract."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Literal

from evaluation.compare_retrieval import IMAGE, compare
from evaluation.run_synthetic_retrieval import MANIFEST, ROOT, Method, Strict, frozen_bytes, publish

RESULTS = Path("evaluation/results/synthetic-retrieval/v1")
DEV = RESULTS / "development"
PLAN = ROOT / "plan.json"
HOLDOUT = RESULTS / "holdout"
SOURCES = (
    "evaluation/retrieval_corpus.py",
    "evaluation/run_synthetic_retrieval.py",
    "evaluation/score_synthetic_retrieval.py",
    "evaluation/compare_retrieval.py",
    "evaluation/select_retrieval.py",
    "evaluation/retrieval_holdout.py",
    "src/agentops_incident_commander/infrastructure/memory_embeddings.py",
    "uv.lock",
)


class Plan(Strict):
    schema_version: Literal["synthetic-retrieval-plan/1.0.0"] = "synthetic-retrieval-plan/1.0.0"
    manifest_sha256: str = MANIFEST
    image: str = IMAGE
    methods: tuple[Method, Method, Method]
    selection_sha256: str
    source_hashes: dict[str, str]
    seed: Literal[271828] = 271828
    bootstrap_draws: Literal[10000] = 10000
    confidence_percent: Literal[95] = 95
    cluster: Literal["family"] = "family"
    failure_limit: Literal[0] = 0
    safety_violation_limit: Literal[0] = 0


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_plan() -> Plan:
    plan = Plan.model_validate_json(PLAN.read_bytes())
    if (
        plan.manifest_sha256 != MANIFEST
        or plan.image != IMAGE
        or plan.source_hashes != {s: sha(Path(s)) for s in SOURCES}
    ):
        raise ValueError("frozen retrieval implementation drift")
    if [m.name for m in plan.methods] != ["lexical", "pgvector", "hybrid"]:
        raise ValueError("unexpected comparison methods")
    return plan


def main() -> None:
    plan = check_plan()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], timeout=15, text=True).strip()
    branch = subprocess.check_output(["git", "symbolic-ref", "HEAD"], timeout=15, text=True).strip()
    remote = subprocess.check_output(
        ["git", "ls-remote", "origin", branch], timeout=30, text=True
    ).strip()
    if (
        remote != f"{revision}\t{branch}"
        or subprocess.check_output(["git", "show", f"{revision}:{PLAN.as_posix()}"], timeout=15)
        != PLAN.read_bytes()
    ):
        raise ValueError("push the frozen retrieval plan before dispatch")
    raw = frozen_bytes(ROOT, "inputs/holdout.json")
    HOLDOUT.mkdir(exist_ok=False)
    (HOLDOUT / "revision.txt").write_bytes((revision + "\n").encode())
    publish(HOLDOUT / "rankings.json", compare(raw, plan.methods))


if __name__ == "__main__":
    main()
