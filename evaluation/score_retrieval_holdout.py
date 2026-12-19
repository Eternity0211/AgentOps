"""Score the sealed synthetic retrieval holdout without running a ranker."""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from evaluation.compare_retrieval import Rankings
from evaluation.retrieval_holdout import HOLDOUT, PLAN, check_plan, sha
from evaluation.run_synthetic_retrieval import ROOT, Strict, publish
from evaluation.score_synthetic_retrieval import Quality, Report, score


class Estimate(Strict):
    value: float
    lower: float
    upper: float


class Interval(Strict):
    families: int
    estimates: dict[str, Estimate]
    differences_from_lexical: dict[str, Estimate]


class Summary(Strict):
    schema_version: Literal["synthetic-holdout/1.0.0"] = "synthetic-holdout/1.0.0"
    plan_sha256: str
    archive_sha256: str
    accepted: bool
    reports: tuple[Report, ...]
    intervals: dict[str, Interval]


def p95(values: list[float]) -> float:
    return sorted(values)[math.ceil(len(values) * 0.95) - 1]


def paired(
    families: list[str],
    arms: dict[str, list[float]],
    stat: Callable[[list[float]], float],
    seed: int,
    draws: int,
) -> Interval:
    groups = sorted(set(families))
    if not groups or any(len(x) != len(families) for x in arms.values()):
        raise ValueError("incomplete paired input")
    members = {g: [i for i, f in enumerate(families) if f == g] for g in groups}
    rng = random.Random(seed)
    samples: dict[str, list[float]] = {name: [] for name in arms}
    for _ in range(draws):
        indices = [i for g in rng.choices(groups, k=len(groups)) for i in members[g]]
        for name, values in arms.items():
            samples[name].append(stat([values[i] for i in indices]))

    def estimate(value: float, distribution: list[float]) -> Estimate:
        ordered = sorted(distribution)
        return Estimate(
            value=value,
            lower=ordered[math.ceil(draws * 0.025) - 1],
            upper=ordered[math.ceil(draws * 0.975) - 1],
        )

    return Interval(
        families=len(groups),
        estimates={n: estimate(stat(v), samples[n]) for n, v in arms.items()},
        differences_from_lexical={
            n: estimate(
                stat(v) - stat(arms["lexical"]),
                [a - b for a, b in zip(samples[n], samples["lexical"], strict=True)],
            )
            for n, v in arms.items()
            if n != "lexical"
        },
    )


def summarize(path: Path) -> Summary:
    plan = check_plan()
    rankings = Rankings.model_validate_json(path.read_bytes())
    if tuple(r.method for r in rankings.runs) != plan.methods:
        raise ValueError("holdout method drift")
    reports = tuple(score(ROOT, "holdout", r.model_dump_json().encode()) for r in rankings.runs)
    intervals = {}
    for metric in Quality.model_fields:
        intervals[metric] = paired(
            [q.family for q in reports[0].queries if q.quality],
            {
                r.method.name: [getattr(q.quality, metric) for q in r.queries if q.quality]
                for r in reports
            },
            statistics.fmean,
            plan.seed,
            plan.bootstrap_draws,
        )
    for metric in ("false_match", "abstained"):
        intervals[metric] = paired(
            [q.family for q in reports[0].queries if q.quality is None],
            {
                r.method.name: [float(getattr(q, metric)) for q in r.queries if q.quality is None]
                for r in reports
            },
            statistics.fmean,
            plan.seed,
            plan.bootstrap_draws,
        )
    for field in ("latency_ns", "context_bytes"):
        for suffix, fn in (("median", statistics.median), ("p95", p95)):
            intervals[field + "_" + suffix] = paired(
                [q.family for q in reports[0].queries],
                {
                    r.method.name: [float(getattr(p, field)) for p in r.predictions]
                    for r in rankings.runs
                },
                fn,
                plan.seed,
                plan.bootstrap_draws,
            )
    return Summary(
        plan_sha256=sha(PLAN),
        archive_sha256=sha(path),
        accepted=all(r.failures == 0 and r.safety_passed for r in reports),
        reports=reports,
        intervals=intervals,
    )


if __name__ == "__main__":
    publish(HOLDOUT / "summary.json", summarize(HOLDOUT / "rankings.json"))
