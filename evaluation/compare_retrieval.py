"""Run development rankings in a disposable PostgreSQL database without judgments."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import psycopg
from testcontainers.community.postgres import PostgresContainer

from agentops_incident_commander.domain import Sha256Digest
from agentops_incident_commander.infrastructure.memory_embeddings import (
    DeterministicIncidentMemoryEmbedder,
)
from evaluation.retrieval_corpus import Corpus, History, Observation
from evaluation.run_synthetic_retrieval import (
    ROOT,
    Hit,
    Method,
    Run,
    Strict,
    eligible,
    frozen_bytes,
    lexical,
    publish,
    run,
)

IMAGE = "pgvector/pgvector:0.8.6-pg18"
GRID = tuple(
    Method(
        name="lexical" if w == 1 else "pgvector" if w == 0 else "hybrid",
        lexical_weight=w,
        threshold=t,
    )
    for w in (1.0, 0.0, 0.25, 0.5, 0.75)
    for t in (0.05, 0.10, 0.15, 0.20, 0.30, 0.50)
)


class Rankings(Strict):
    server_version: int
    vector_version: str
    runs: tuple[Run, ...]


def vector(service: str, text: str) -> str:
    digest = Sha256Digest(
        hashlib.sha256(json.dumps([service, text], separators=(",", ":")).encode()).hexdigest()
    )
    return json.dumps(DeterministicIncidentMemoryEmbedder().vector_for_fingerprint(digest))


class VectorRanker:
    def __init__(self, db: psycopg.Connection[tuple[object, ...]], weight: float):
        self.db = db
        self.weight = weight

    def __call__(self, q: Observation, pool: tuple[History, ...]) -> tuple[Hit, ...]:
        try:
            rows = self.db.execute(
                """SELECT id, 1-distance FROM (
                    SELECT id, embedding <=> %s::vector AS distance
                    FROM histories WHERE tenant=%s AND id<>%s AND closed_at<%s
                    AND id=ANY(%s)
                ) AS distances WHERE distance BETWEEN 0 AND 1""",
                (
                    vector(q.service, q.symptoms),
                    q.tenant,
                    q.incident_id,
                    q.observed_at,
                    [h.incident_id for h in pool],
                ),
            ).fetchall()
        except psycopg.errors.QueryCanceled as error:
            raise TimeoutError from error
        except psycopg.Error as error:
            raise OSError from error
        scores = {str(i): float(str(s)) for i, s in rows}
        if self.weight:
            for hit in lexical(q, pool):
                scores[hit.incident_id] = self.weight * hit.score + (1 - self.weight) * scores.get(
                    hit.incident_id, 0.0
                )
        return tuple(Hit(incident_id=i, score=s) for i, s in scores.items())


def compare(raw: bytes, methods: tuple[Method, ...]) -> Rankings:
    corpus = Corpus.model_validate_json(raw)
    with (
        PostgresContainer(IMAGE, driver="psycopg") as postgres,
        psycopg.connect(
            postgres.get_connection_url(driver=None),
            connect_timeout=10,
            options="-c statement_timeout=5000",
            autocommit=True,
        ) as db,
    ):
        db.execute("CREATE EXTENSION IF NOT EXISTS vector")
        version = db.execute(
            "SELECT extversion FROM pg_extension WHERE extname='vector'"
        ).fetchone()
        if not version or version[0] != "0.8.6" or db.info.server_version // 10000 != 18:
            raise ValueError("unexpected database version")
        db.execute("""CREATE TEMP TABLE histories(
            id text PRIMARY KEY, tenant text, closed_at timestamptz, embedding vector(16))""")
        with db.cursor() as cur:
            cur.executemany(
                "INSERT INTO histories VALUES (%s,%s,%s,%s::vector)",
                [
                    (h.incident_id, h.tenant, h.closed_at, vector(h.service, h.summary))
                    for h in corpus.histories
                    if any(eligible(q, h) for q in corpus.queries)
                ],
            )
        results = tuple(
            run(raw, m, lexical if m.name == "lexical" else VectorRanker(db, m.lexical_weight))
            for m in methods
        )
        return Rankings(
            server_version=db.info.server_version, vector_version=str(version[0]), runs=results
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError("ranking archive exists")
    publish(args.output, compare(frozen_bytes(ROOT, "inputs/development.json"), GRID))


if __name__ == "__main__":
    main()
