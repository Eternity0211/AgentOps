"""Post-ranking evaluation of synthetic incident retrieval."""

from __future__ import annotations

import argparse
import hashlib
import math
import statistics
from pathlib import Path
from typing import Literal

from evaluation.retrieval_corpus import Corpus
from evaluation.run_synthetic_retrieval import (
    ROOT,
    Method,
    Run,
    Strict,
    context_size,
    eligible,
    frozen_bytes,
    publish,
)


class Judgment(Strict):
    family: str
    template: str
    grades: dict[str, Literal[1, 2, 3]]


class Labels(Strict):
    schema_version: Literal["synthetic-qrels/1.0.0"]
    input_sha256: str
    judgments: dict[str, Judgment]


class Quality(Strict):
    recall_3: float
    recall_5: float
    hit_3: float
    hit_5: float
    mrr: float
    ndcg_5: float


class ScoredQuery(Strict):
    query_id: str
    family: str
    returned_grades: tuple[int, ...]
    quality: Quality | None
    false_match: bool
    abstained: bool


class Distribution(Strict):
    median: float
    p95: int


class Report(Strict):
    schema_version: Literal["synthetic-retrieval-score/1.0.0"] = "synthetic-retrieval-score/1.0.0"
    method: Method
    ranking_sha256: str
    answerable: int
    empty: int
    failures: int
    safety_passed: bool
    mean: Quality
    false_match_rate: float
    abstention_rate: float
    latency_ns: Distribution
    context_bytes: Distribution
    queries: tuple[ScoredQuery, ...]


def quality(grades: tuple[int, ...], relevant: list[int]) -> Quality:
    def dcg(values: tuple[int, ...]) -> float:
        return math.fsum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(values[:5]))

    ideal = tuple(sorted(relevant, reverse=True))
    first = next((1 / i for i, g in enumerate(grades, 1) if g), 0.0)
    return Quality(
        recall_3=sum(bool(g) for g in grades[:3]) / len(ideal),
        recall_5=sum(bool(g) for g in grades[:5]) / len(ideal),
        hit_3=float(any(grades[:3])),
        hit_5=float(any(grades[:5])),
        mrr=first,
        ndcg_5=dcg(grades) / dcg(ideal),
    )


def distribution(values: list[int]) -> Distribution:
    return Distribution(
        median=statistics.median(values), p95=sorted(values)[math.ceil(len(values) * 0.95) - 1]
    )


def score(root: Path, split: Literal["development", "holdout"], raw: bytes) -> Report:
    run = Run.model_validate_json(raw)
    source = frozen_bytes(root, f"inputs/{split}.json")
    corpus = Corpus.model_validate_json(source)
    if corpus.split != split or run.input_sha256 != hashlib.sha256(source).hexdigest():
        raise ValueError("ranking input mismatch")
    if [p.query_id for p in run.predictions] != [q.incident_id for q in corpus.queries]:
        raise ValueError("ranking census mismatch")
    for q, p in zip(corpus.queries, run.predictions, strict=True):
        if p.failure and p.hits:
            raise ValueError("failure returned context")
        if context_size(q, corpus.histories, p.hits) != p.context_bytes:
            raise ValueError("context size mismatch")
        if any(h.score < run.method.threshold for h in p.hits) or list(p.hits) != sorted(
            p.hits, key=lambda h: (-h.score, h.incident_id)
        ):
            raise ValueError("ranking order or threshold mismatch")

    labels = Labels.model_validate_json(frozen_bytes(root, f"evaluator_only/{split}.json"))
    if labels.input_sha256 != run.input_sha256 or set(labels.judgments) != {
        q.incident_id for q in corpus.queries
    }:
        raise ValueError("judgment binding mismatch")
    rows = []
    for q, p in zip(corpus.queries, run.predictions, strict=True):
        label = labels.judgments[q.incident_id]
        if not label.grades.keys() <= {h.incident_id for h in corpus.histories if eligible(q, h)}:
            raise ValueError("inadmissible judgment")
        grades = tuple(label.grades.get(h.incident_id, 0) for h in p.hits)
        rows.append(
            ScoredQuery(
                query_id=q.incident_id,
                family=label.family,
                returned_grades=grades,
                quality=quality(grades, list(label.grades.values())) if label.grades else None,
                false_match=not label.grades and bool(p.hits),
                abstained=not label.grades and not p.hits and p.failure is None,
            )
        )
    positives = [r.quality for r in rows if r.quality is not None]
    empty = len(rows) - len(positives)
    means = Quality.model_validate(
        {k: statistics.fmean(getattr(m, k) for m in positives) for k in Quality.model_fields}
    )
    return Report(
        method=run.method,
        ranking_sha256=hashlib.sha256(raw).hexdigest(),
        answerable=len(positives),
        empty=empty,
        failures=sum(p.failure is not None for p in run.predictions),
        safety_passed=all(p.failure != "UNSAFE_RANKING" for p in run.predictions),
        mean=means,
        false_match_rate=sum(r.false_match for r in rows) / empty,
        abstention_rate=sum(r.abstained for r in rows) / empty,
        latency_ns=distribution([p.latency_ns for p in run.predictions]),
        context_bytes=distribution([p.context_bytes for p in run.predictions]),
        queries=tuple(rows),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ranking", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    publish(args.output, score(ROOT, "development", args.ranking.read_bytes()))


if __name__ == "__main__":
    main()
