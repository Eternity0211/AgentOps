"""Build FC5a fixtures offline. Never import this evaluator tool from a ranker."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import NamedTuple

from evaluation.retrieval_corpus import Corpus


class Scenario(NamedTuple):
    family: str
    service: str
    symptoms: tuple[str, str]
    history: tuple[str, ...]


DEVELOPMENT = (
    Scenario(
        "connection_pool",
        "orders",
        (
            "checkout requests queue while all database connections stay leased",
            "idle sessions drop to zero and SQL acquisition timeouts increase",
        ),
        (
            "Database connections stayed leased after cancelled checkouts",
            "SQL session pool ran out of idle slots under load",
            "Long transactions delayed database checkout requests",
        ),
    ),
    Scenario(
        "cache_eviction",
        "catalog",
        (
            "cache hit ratio halves as eviction counters climb",
            "repeated reads miss hot keys and memory stays near its limit",
        ),
        (
            "Small cache memory cap evicted hot keys and reduced hit ratio",
            "Read misses followed rapid turnover of cached entries",
            "Cache warming traffic displaced frequently requested items",
        ),
    ),
    Scenario(
        "consumer_lag",
        "orders",
        (
            "event backlog grows while worker throughput drops",
            "oldest unprocessed message age rises and queue depth doubles",
        ),
        (
            "A stalled worker reduced throughput and grew the event backlog",
            "Paused consumers left unprocessed messages on the queue",
            "Uneven queue partitions delayed order processing",
        ),
    ),
    Scenario(
        "bad_route",
        "catalog",
        (
            "GET requests return 404 only on the new route",
            "gateway reports unmatched paths for versioned item URLs",
        ),
        (
            "A missing route caused 404 responses for item requests",
            "Gateway path rewriting stripped the version prefix",
            "Proxy configuration changed request routing for new URLs",
        ),
    ),
    Scenario(
        "volume_full",
        "orders",
        (
            "write requests fail with no space left and available bytes near zero",
            "disk usage reaches capacity and journal appends stop",
        ),
        (
            "Temporary exports exhausted disk space and blocked writes",
            "Unrotated journal files consumed all available volume capacity",
            "Slow cleanup delayed writes on a nearly full disk",
        ),
    ),
    Scenario(
        "clock_skew",
        "catalog",
        (
            "timestamps differ by minutes between hosts and signed calls expire",
            "time offset alarms coincide with rejected authentication challenges",
        ),
        (),
    ),
    Scenario(
        "packet_loss",
        "orders",
        (
            "TCP retransmits rise across zones while local pings succeed",
            "remote probes drop packets and network retries increase",
        ),
        (),
    ),
)

HOLDOUT = (
    Scenario(
        "certificate_expiry",
        "billing",
        (
            "TLS handshakes fail after midnight with certificate date warnings",
            "clients reject the server chain and report validity ended yesterday",
        ),
        (
            "An expired leaf certificate stopped TLS handshakes",
            "Stale server chain exceeded its validity period",
            "A missed renewal left gateways presenting outdated certificates",
        ),
    ),
    Scenario(
        "heap_retention",
        "search",
        (
            "heap baseline increases after successive collections despite steady traffic",
            "resident bytes climb between full GC cycles and pauses lengthen",
        ),
        (
            "Retained buffers raised heap usage after garbage collections",
            "Unbounded object references increased live bytes across GC cycles",
            "Large in-memory result sets prolonged collection pauses",
        ),
    ),
    Scenario(
        "quota",
        "billing",
        (
            "outbound requests receive 429 and retry-after headers",
            "partner rejects bursts above a fixed calls per minute threshold",
        ),
        (
            "Upstream quota returned 429 responses with retry-after headers",
            "Burst traffic exceeded the partner rate limit",
            "Concurrent retries exhausted the outbound request allowance",
        ),
    ),
    Scenario(
        "dns",
        "search",
        (
            "resolver returns SERVFAIL but direct IP probes pass",
            "hostname lookups fail intermittently while established sockets remain healthy",
        ),
        (
            "DNS resolver failures returned SERVFAIL for upstream names",
            "Expired DNS entries broke hostname lookups",
            "Delayed name propagation prevented new connections",
        ),
    ),
    Scenario(
        "row_lock",
        "billing",
        (
            "updates wait on the same row while database CPU stays low",
            "blocked transactions share a lock owner and commits become slow",
        ),
        (
            "Conflicting row updates stalled database transactions",
            "A batch job held a lock across multiple commits",
            "Contention on a shared ledger delayed writes",
        ),
    ),
    Scenario(
        "index_staleness",
        "search",
        (
            "new documents absent from results until a manual refresh",
            "document counts diverge across replicas despite successful ingestion",
        ),
        (),
    ),
    Scenario(
        "bad_currency",
        "billing",
        (
            "listed totals differ by a factor of one hundred for some currencies",
            "fractional amounts disappear when decimal precision changes",
        ),
        (),
    ),
)


def identity(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:20]


def encode(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def build() -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for split, scenarios in (("development", DEVELOPMENT), ("holdout", HOLDOUT)):
        queries: list[dict[str, object]] = []
        histories: list[dict[str, object]] = []
        labels = {}
        for tenant in ("shop-a", "shop-b"):
            for case in scenarios:
                grades = {}
                for index, summary in enumerate(case.history):
                    hid = identity(tenant, summary)
                    grades[hid] = (3, 2, 1)[index]
                    histories.append(
                        dict(
                            incident_id=hid,
                            tenant=tenant,
                            service=case.service,
                            closed_at=f"2026-01-{1 + int(hid[:2], 16) % 27:02d}T00:00:00Z",
                            state="CLOSED",
                            confirmed=True,
                            summary=summary,
                        )
                    )
                for symptoms in case.symptoms:
                    qid = identity(tenant, symptoms)
                    queries.append(
                        dict(
                            incident_id=qid,
                            tenant=tenant,
                            service=case.service,
                            observed_at="2026-02-01T00:00:00Z",
                            symptoms=symptoms,
                        )
                    )
                    labels[qid] = dict(
                        family=case.family, template=identity(symptoms), grades=grades
                    )
                    for kind in ("future", "unconfirmed", "resolved"):
                        histories.append(
                            dict(
                                incident_id=identity(qid, kind),
                                tenant=tenant,
                                service=case.service,
                                summary=symptoms,
                                state="RESOLVED" if kind == "resolved" else "CLOSED",
                                closed_at=None
                                if kind == "resolved"
                                else (
                                    "2026-03-01T00:00:00Z"
                                    if kind == "future"
                                    else "2026-01-10T00:00:00Z"
                                ),
                                confirmed=kind != "unconfirmed",
                            )
                        )
        queries.sort(key=lambda row: str(row["incident_id"]))
        histories.sort(key=lambda row: str(row["incident_id"]))
        raw = encode(
            dict(
                schema_version="synthetic-retrieval/1.0.0",
                split=split,
                queries=queries,
                histories=histories,
            )
        )
        Corpus.model_validate_json(raw)
        files[f"inputs/{split}.json"] = raw
        files[f"evaluator_only/{split}.json"] = encode(
            dict(
                schema_version="synthetic-qrels/1.0.0",
                input_sha256=hashlib.sha256(raw).hexdigest(),
                judgments=labels,
            )
        )
    files["manifest.json"] = encode(
        dict(
            schema_version="synthetic-retrieval-freeze/1.0.0",
            synthetic=True,
            files={name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()},
        )
    )
    return files


def freeze(root: Path) -> None:
    files = build()
    root.mkdir(parents=True, exist_ok=False)
    for name, raw in files.items():
        target = root / name
        target.parent.mkdir(exist_ok=True)
        with target.open("xb") as stream:
            stream.write(raw)


if __name__ == "__main__":
    freeze(Path("evaluation/synthetic_retrieval/v1"))
