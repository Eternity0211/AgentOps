"""Choose one operating point per retrieval method using development predictions only."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
from typing import Literal

from evaluation.compare_retrieval import GRID, Rankings
from evaluation.retrieval_holdout import DEV, PLAN, SOURCES, Plan, sha
from evaluation.run_synthetic_retrieval import ROOT, Method, Strict, publish
from evaluation.score_synthetic_retrieval import Distribution, Quality, score


class Trial(Strict):
    method: Method
    mean: Quality
    false_match_rate: float
    abstention_rate: float
    failures: int
    safety_passed: bool
    latency_ns: Distribution
    context_bytes: Distribution


class Selection(Strict):
    schema_version: Literal["retrieval-selection/1.0.0"] = "retrieval-selection/1.0.0"
    rankings_sha256: str
    trials: tuple[Trial, ...]
    selected: tuple[Method, ...]


def choose(trials: tuple[Trial, ...]) -> tuple[Method, ...]:
    return tuple(
        max(
            (r for r in trials if r.method.name == name and r.safety_passed and not r.failures),
            key=lambda r: (
                r.mean.ndcg_5 - r.false_match_rate,
                r.mean.recall_5,
                r.method.lexical_weight,
                r.method.threshold,
            ),
        ).method
        for name in ("lexical", "pgvector", "hybrid")
    )


def select(raw: bytes) -> Selection:
    rankings = Rankings.model_validate_json(raw)
    if tuple(r.method for r in rankings.runs) != GRID:
        raise ValueError("development grid mismatch")
    trials = []
    for run in rankings.runs:
        report = score(ROOT, "development", run.model_dump_json().encode())
        trials.append(Trial.model_validate(report.model_dump(include=set(Trial.model_fields))))
    return Selection(
        rankings_sha256=hashlib.sha256(raw).hexdigest(),
        trials=tuple(trials),
        selected=choose(tuple(trials)),
    )


def freeze() -> None:
    selection = select((DEV / "rankings.json").read_bytes())
    path = DEV / "selection.json"
    if selection != Selection.model_validate_json(path.read_bytes()):
        raise ValueError("development selection mismatch")
    a, b, c = selection.selected
    publish(
        PLAN,
        Plan(
            methods=(a, b, c),
            selection_sha256=sha(path),
            source_hashes={s: sha(Path(s)) for s in SOURCES},
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rankings", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    publish(args.output, select(args.rankings.read_bytes()))


if __name__ == "__main__":
    main()
