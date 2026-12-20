"""Evaluator-only validation of a privately authorized closed-incident cohort."""

import argparse
import hashlib
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter

from agentops_incident_commander.domain import (
    ArtifactId,
    IncidentMemoryProjection,
    PromptInjectionStatus,
    RedactionTransformId,
    inspect_untrusted_telemetry,
    redact_sensitive_data,
)
from agentops_incident_commander.domain.memory_embeddings import MAX_MEMORY_LOOKBACK

Digest = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Permission(Strict):
    schema_version: Literal["history-permission/1.0.0"]
    purpose: Literal["offline-retrieval-evaluation"]
    tenant_id: Identifier
    consent_sha256: Digest
    redaction_review_sha256: Digest
    retention_decision_sha256: Digest
    authorized_from: AwareDatetime
    expires_at: AwareDatetime
    history_sha256: Digest
    queries_sha256: Digest
    judgments_sha256: Digest
    preparer_sha256: Digest
    resolution_sha256_by_incident: dict[Identifier, Digest]


class Query(Strict):
    incident_id: Identifier
    tenant_id: Identifier
    service: str = Field(pattern="^[a-z][a-z0-9-]{0,127}$")
    observed_at: AwareDatetime
    symptoms: str = Field(min_length=8, max_length=512)


class Queries(Strict):
    schema_version: Literal["history-queries/1.0.0"]
    rows: tuple[Query, ...] = Field(min_length=1)


class Review(Strict):
    query_id: Identifier
    reviewer_sha256: Digest
    review_record_sha256: Digest
    grades: dict[Identifier, Annotated[int, Field(ge=1, le=3)]]


class Judgments(Strict):
    schema_version: Literal["history-judgments/1.0.0"]
    history_sha256: Digest
    queries_sha256: Digest
    reviews: tuple[Review, ...] = Field(min_length=1)


def require(ok: bool) -> None:
    if not ok:
        raise ValueError("history admission failed")


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    require(len(values) == len(pairs))
    return values


def verified(path: Path, expected: str) -> bytes:
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest() == expected)
    json.loads(data, object_pairs_hook=unique)
    return data


def safe(text: str) -> None:
    require(text.isprintable() and text == text.strip())
    result = redact_sensitive_data(
        text,
        transform_id=RedactionTransformId("history-preflight"),
        lineage_key=secrets.token_bytes(32),
    )
    require(text == result.value)
    inspection = inspect_untrusted_telemetry(
        text, source_artifact_id=ArtifactId("history-preflight")
    )
    require(inspection.status is PromptInjectionStatus.NONE)


def check(
    permission: Path,
    approved_sha256: str,
    history: Path,
    queries: Path,
    judgments: Path,
    *,
    at: datetime,
) -> dict[str, Any]:
    grant = Permission.model_validate_json(verified(permission, approved_sha256))
    require(grant.authorized_from <= at < grant.expires_at)
    require(len({p.resolve(strict=True) for p in (permission, history, queries, judgments)}) == 4)
    raw = verified(history, grant.history_sha256)
    adapter = TypeAdapter(tuple[IncidentMemoryProjection, ...])
    rows = adapter.validate_json(raw, strict=True)
    # Reject silently ignored fields and values normalized differently from the export.
    require(
        bool(rows)
        and json.dumps(json.loads(raw), sort_keys=True)
        == json.dumps(adapter.dump_python(rows, mode="json"), sort_keys=True)
    )
    sources = {item.source_incident_id.value: item for item in rows}
    require(len(sources) == len(rows) == len({item.id for item in rows}))
    require(sources.keys() == grant.resolution_sha256_by_incident.keys())
    for item in rows:
        require(item.tenant_id.value == grant.tenant_id)
        safe(item.root_cause_summary)
        safe(item.outcome_summary)
    observations = Queries.model_validate_json(verified(queries, grant.queries_sha256))
    by_id = {q.incident_id: q for q in observations.rows}
    require(len(by_id) == len(observations.rows) and sources.keys().isdisjoint(by_id))
    cutoff = max(item.projected_at for item in rows)
    for query in observations.rows:
        require(query.tenant_id == grant.tenant_id and cutoff < query.observed_at <= at)
        safe(query.symptoms)
    labels = Judgments.model_validate_json(verified(judgments, grant.judgments_sha256))
    require(
        labels.history_sha256 == grant.history_sha256
        and labels.queries_sha256 == grant.queries_sha256
    )
    require(
        len(labels.reviews) == len(by_id) and {r.query_id for r in labels.reviews} == by_id.keys()
    )
    for review in labels.reviews:
        require(review.reviewer_sha256 != grant.preparer_sha256)
        query = by_id[review.query_id]
        for source in review.grades:
            require(
                source in sources
                and query.observed_at - sources[source].closed_at <= MAX_MEMORY_LOOKBACK
            )
    return {
        "schema_version": "history-preflight/1.0.0",
        "permission_sha256": approved_sha256,
        "checked_at": at.astimezone(UTC).isoformat(),
        "expires_at": grant.expires_at.astimezone(UTC).isoformat(),
        "histories": len(rows),
        "queries": len(by_id),
        "status": "STRUCTURAL_CHECKS_PASSED",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    for name in ("permission", "history", "queries", "judgments"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--approved-sha256", required=True)
    args = parser.parse_args()
    try:
        result = check(
            args.permission,
            args.approved_sha256,
            args.history,
            args.queries,
            args.judgments,
            at=datetime.now(UTC),
        )
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        parser.error("private history inputs rejected")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
