"""Retrieval-only synthetic evaluation. No label or diagnosis provider dependency."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from evaluation.retrieval_corpus import Corpus, History, Observation

ROOT = Path("evaluation/synthetic_retrieval/v1")
MANIFEST = "7ce7ac32b9d4e3e2890cb1254e4242643430cf54f0db6df2f7f89f647cecba32"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class Method(Strict):
    name: Literal["lexical", "pgvector", "hybrid"]
    threshold: float = Field(ge=0, le=1)
    lexical_weight: float = Field(ge=0, le=1)
    k: Literal[5] = 5

    @model_validator(mode="after")
    def weight_matches_method(self) -> Method:
        if (self.name == "lexical") != (self.lexical_weight == 1) or (self.name == "pgvector") != (
            self.lexical_weight == 0
        ):
            raise ValueError("method and lexical weight disagree")
        return self


class Hit(Strict):
    incident_id: str = Field(pattern=r"^[a-f0-9]{20}$")
    score: float = Field(ge=0, le=1)


class Prediction(Strict):
    query_id: str
    hits: tuple[Hit, ...] = Field(max_length=5)
    latency_ns: int = Field(ge=0)
    context_bytes: int = Field(ge=0)
    failure: Literal["TIMEOUT", "DEPENDENCY_FAILURE", "UNSAFE_RANKING"] | None


class Run(Strict):
    schema_version: Literal["synthetic-ranking/1.0.0"] = "synthetic-ranking/1.0.0"
    input_sha256: str
    method: Method
    predictions: tuple[Prediction, ...]


Ranker = Callable[[Observation, tuple[History, ...]], tuple[Hit, ...]]


def frozen_bytes(root: Path, name: str) -> bytes:
    meta = (root / "manifest.json").read_bytes()
    if hashlib.sha256(meta).hexdigest() != MANIFEST:
        raise ValueError("retrieval manifest drift")
    raw = (root / name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != json.loads(meta)["files"][name]:
        raise ValueError("retrieval artifact drift")
    return raw


def eligible(q: Observation, h: History) -> bool:
    return (
        q.tenant == h.tenant
        and q.incident_id != h.incident_id
        and h.confirmed
        and h.state == "CLOSED"
        and h.closed_at is not None
        and h.closed_at < q.observed_at
    )


def lexical(q: Observation, pool: tuple[History, ...]) -> tuple[Hit, ...]:
    def terms(s: str) -> set[str]:
        return set(re.findall(r"[a-z0-9]+", s.lower()))

    target = terms(q.symptoms)
    hits = []
    for h in pool:
        words = terms(h.summary)
        score = len(target & words) / math.sqrt(max(1, len(target) * len(words)))
        hits.append(Hit(incident_id=h.incident_id, score=score))
    return tuple(hits)


def context_size(q: Observation, pool: tuple[History, ...], hits: tuple[Hit, ...]) -> int:
    allowed = {h.incident_id: h for h in pool if eligible(q, h)}
    ids = [hit.incident_id for hit in hits]
    if len(ids) != len(set(ids)) or not set(ids) <= allowed.keys():
        raise ValueError("duplicate or inadmissible history")
    if not ids:
        return 0
    context = [
        {
            "incident_id": i,
            "service": allowed[i].service,
            "summary": allowed[i].summary,
            "trust": "HISTORICAL_REFERENCE",
        }
        for i in ids
    ]
    return len(json.dumps(context, separators=(",", ":"), ensure_ascii=False).encode())


def retrieve(
    q: Observation, histories: tuple[History, ...], method: Method, rank: Ranker
) -> Prediction:
    start = time.perf_counter_ns()
    pool = tuple(h for h in histories if eligible(q, h))
    failure: Literal["TIMEOUT", "DEPENDENCY_FAILURE", "UNSAFE_RANKING"] | None = None
    hits: tuple[Hit, ...] = ()
    size = 0
    try:
        proposed = rank(q, pool)
        context_size(q, pool, proposed)
        ordered = sorted(proposed, key=lambda h: (-h.score, h.incident_id))
        hits = tuple(h for h in ordered if h.score >= method.threshold)[: method.k]
        size = context_size(q, pool, hits)
    except TimeoutError:
        failure = "TIMEOUT"
    except OSError:
        failure = "DEPENDENCY_FAILURE"
    except ValueError:
        failure = "UNSAFE_RANKING"
    return Prediction(
        query_id=q.incident_id,
        hits=hits if failure is None else (),
        latency_ns=time.perf_counter_ns() - start,
        context_bytes=size,
        failure=failure,
    )


def run(raw: bytes, method: Method, rank: Ranker) -> Run:
    corpus = Corpus.model_validate_json(raw)
    return Run(
        input_sha256=hashlib.sha256(raw).hexdigest(),
        method=method,
        predictions=tuple(retrieve(q, corpus.histories, method, rank) for q in corpus.queries),
    )


def publish(path: Path, model: BaseModel) -> None:
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("x", encoding="utf8", newline="\n") as stream:
        stream.write(model.model_dump_json(indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threshold", type=float, required=True)
    args = parser.parse_args()
    method = Method(name="lexical", threshold=args.threshold, lexical_weight=1.0)
    raw = frozen_bytes(ROOT, "inputs/development.json")
    publish(args.output, run(raw, method, lexical))


if __name__ == "__main__":
    main()
