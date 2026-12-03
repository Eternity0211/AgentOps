"""Redact and commit bounded output from the production Diagnosis read tools."""

from __future__ import annotations

import asyncio
import hmac
import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application.tool_gateway import ToolCallRequest, ToolCallResult
from agentops_incident_commander.domain import (
    ArtifactContent,
    ArtifactId,
    ArtifactStorage,
    AuditEvent,
    AuditEventId,
    AuditTarget,
    EvidenceBuildRequest,
    EvidenceId,
    EvidenceLineage,
    EvidenceNormalizer,
    EvidenceSourceType,
    EvidenceValidationStatus,
    InjectionReason,
    InvalidDomainValueError,
    NormalizedEvidence,
    NormalizedQuery,
    OpaqueIdentifier,
    Permission,
    PromptInjectionStatus,
    QualitySignals,
    QueryParameter,
    RedactionStatus,
    RedactionTransformId,
    Sha256Digest,
    TrustClassification,
    as_utc,
    inspect_untrusted_telemetry,
    quarantine_telemetry,
    redact_sensitive_data,
    require_permission,
    utc_now,
    validate_evidence_content,
)

from .persistence.repositories import AuditRepository, EvidenceRepository
from .production_context import (
    MAX_PRODUCTION_EVIDENCE_BYTES,
    PRODUCTION_EVIDENCE_SOURCES,
    summarize_evidence_artifact,
)

_MAX_GATEWAY_BYTES = 4 * 1024 * 1024
_MAX_TEXT_BYTES = 192
# Each known v1 tool admits a closed subset of its result. No provider metadata or request echo.
_ROW_FIELDS: dict[EvidenceSourceType, dict[str, tuple[str, ...]]] = {
    EvidenceSourceType.METRIC: {"samples": ("observed_at", "value")},
    EvidenceSourceType.LOG: {"records": ("message", "observed_at", "severity")},
    EvidenceSourceType.TRACE: {
        "spans": (
            "trace_id",
            "span_id",
            "parent_span_id",
            "service",
            "operation",
            "started_at",
            "ended_at",
            "status",
        ),
    },
    EvidenceSourceType.DEPLOYMENT: {"records": ("deployment_id", "occurred_at", "version")},
    EvidenceSourceType.TOPOLOGY: {
        "nodes": ("service", "kind"),
        "edges": ("source", "target", "relation"),
    },
}


class ProductionDiagnosisEvidenceWriter:
    """Commit a verified Artifact before publishing its immutable Evidence reference."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        storage: ArtifactStorage,
        *,
        artifact_locator: Callable[[ArtifactId], str],
        encrypted: bool,
        lineage_key: bytes,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        if (
            not isinstance(lineage_key, bytes)
            or len(lineage_key) < 32
            or type(encrypted) is not bool
        ):
            raise InvalidDomainValueError("Diagnosis Evidence storage settings are invalid")
        self._sessions = sessions
        self._storage = storage
        self._locator = artifact_locator
        self._encrypted = encrypted
        self._lineage_key = lineage_key
        self._clock = clock

    async def __call__(self, call: ToolCallRequest, result: ToolCallResult) -> EvidenceId:
        require_permission(
            call.principal, Permission.EVIDENCE_READ, tenant_id=call.principal.tenant_id
        )
        observed = as_utc(self._clock())
        id_digest = sha256(
            f"{call.principal.tenant_id.value}:{call.call_id.value}".encode()
        ).hexdigest()
        normalized = self._normalize(call, result, observed, id_digest)
        await asyncio.to_thread(self._write_artifact, call, normalized, observed)
        async with self._sessions.begin() as session:
            await EvidenceRepository(session).add(normalized.evidence, normalized.artifact)
            await AuditRepository(session).append(
                AuditEvent(
                    id=AuditEventId(f"diagnosis-evidence-{id_digest}"),
                    tenant_id=call.principal.tenant_id,
                    type="diagnosis.evidence_persisted",
                    event_version=1,
                    payload_schema_version="diagnosis-evidence/v1",
                    actor_id=call.principal.actor_id,
                    correlation_id=call.correlation_id,
                    causation_id=call.causation_id,
                    target=AuditTarget(
                        "evidence.record", OpaqueIdentifier(normalized.evidence.id.value)
                    ),
                    occurred_at=observed,
                    request_hash=result.content_hash,
                    result_hash=normalized.artifact.content_hash,
                )
            )
        return normalized.evidence.id

    def _write_artifact(
        self, call: ToolCallRequest, normalized: NormalizedEvidence, observed: datetime
    ) -> None:
        stored = self._storage.store(normalized.artifact, normalized.content)
        if stored != normalized.artifact:
            raise InvalidDomainValueError("Diagnosis Artifact store changed metadata")
        content = self._storage.retrieve(
            stored.id, incident_id=call.incident_id, principal=call.principal, at=observed
        )
        validation = validate_evidence_content(normalized.evidence, content, at=observed)
        if content.artifact != stored or validation.status is not EvidenceValidationStatus.VALID:
            raise InvalidDomainValueError("Diagnosis Artifact could not be verified after write")

    def _normalize(
        self, call: ToolCallRequest, result: ToolCallResult, observed: datetime, id_digest: str
    ) -> NormalizedEvidence:
        artifact_id = ArtifactId(f"diagnosis-artifact-{id_digest}")
        transform_id = RedactionTransformId(f"diagnosis-redaction-{id_digest}")
        source_type, source, payload, args = _require_result(call, result)
        projected, signals = _project(source_type, source, payload, args)
        reasons: set[InjectionReason] = set()
        for value in _text_values(projected):
            inspection = inspect_untrusted_telemetry(value, source_artifact_id=artifact_id)
            if inspection.status is PromptInjectionStatus.SUSPECTED:
                reasons.update(quarantine_telemetry(inspection).reasons)
        quarantined = bool(reasons)
        if quarantined:
            projected = {
                "schema_version": "1.0.0",
                "source": source,
                "quarantine_reasons": sorted(reason.value for reason in reasons),
                "records_observed": signals.records_seen,
            }
        redaction = redact_sensitive_data(
            projected, transform_id=transform_id, lineage_key=self._lineage_key
        )
        sanitized = cast(dict[str, Any], redaction.value)
        _bound_messages(sanitized)
        start, end = _observation_window(source_type, args, observed)
        request = EvidenceBuildRequest(
            evidence_id=EvidenceId(f"diagnosis-evidence-{id_digest}"),
            artifact_id=artifact_id,
            tenant_id=call.principal.tenant_id,
            incident_id=call.incident_id,
            source_type=source_type,
            source_instance=source,
            tool_name=call.tool_name,
            tool_version=call.tool_version.value,
            tool_schema_version="1.0.0",
            normalized_query=self._query(args, call.request_hash, transform_id),
            observed_from=start,
            observed_to=end,
            collected_at=observed,
            expires_at=observed + timedelta(hours=1),
            artifact_expires_at=observed + timedelta(days=7),
            parser_version="1.0.0",
            normalizer_version="1.0.0",
            quality_signals=signals,
            lineage=EvidenceLineage(call.call_id, call.workflow_run_id, transform_id),
            trust=TrustClassification.UNTRUSTED_INPUT
            if quarantined
            else TrustClassification.DIRECT_OBSERVATION,
            prompt_injection_status=PromptInjectionStatus.QUARANTINED
            if quarantined
            else PromptInjectionStatus.NONE,
            redaction_status=(
                RedactionStatus.REDACTED
                if source_type in (EvidenceSourceType.LOG, EvidenceSourceType.TRACE)
                else redaction.status
            ),
            encrypted=self._encrypted,
        )
        normalized = EvidenceNormalizer().normalize(request, sanitized)
        if len(normalized.content) > MAX_PRODUCTION_EVIDENCE_BYTES:
            raise InvalidDomainValueError("Diagnosis Artifact exceeds the normalized byte budget")
        normalized = replace(
            normalized, artifact=replace(normalized.artifact, locator=self._locator(artifact_id))
        )
        if not quarantined:
            summarize_evidence_artifact(
                normalized.evidence,
                ArtifactContent(normalized.artifact, normalized.content),
                now=observed,
            )
        return normalized

    def _query(
        self, args: dict[str, Any], request_hash: Sha256Digest, transform_id: RedactionTransformId
    ) -> NormalizedQuery:
        parts = [QueryParameter("request_hash", request_hash.value)]
        projected = {}
        for key, value in args.items():
            if key == "contains":
                digest = hmac.new(self._lineage_key, str(value).encode(), sha256).hexdigest()
                parts.append(QueryParameter("contains_hmac", digest))
            else:
                if type(value) not in (int, str):
                    raise InvalidDomainValueError(
                        "Diagnosis query provenance has invalid parameters"
                    )
                projected[key] = value
        redaction = redact_sensitive_data(
            projected, transform_id=transform_id, lineage_key=self._lineage_key
        )
        safe_args = cast(dict[str, int | str], redaction.value)
        parts.extend(QueryParameter(key, str(value)) for key, value in safe_args.items())
        return NormalizedQuery(tuple(parts))


def _require_result(
    call: ToolCallRequest, result: ToolCallResult
) -> tuple[EvidenceSourceType, str, dict[str, Any], dict[str, Any]]:
    if (
        (result.call_id, result.tool_name, result.tool_version)
        != (call.call_id, call.tool_name, call.tool_version)
        or call.tool_version.value != "1.0.0"
        or len(result.result_json) > _MAX_GATEWAY_BYTES
    ):
        raise InvalidDomainValueError("Diagnosis Tool Gateway result does not match the call")
    body = result.result_json.encode()
    if len(body) > _MAX_GATEWAY_BYTES or sha256(body).hexdigest() != result.content_hash.value:
        raise InvalidDomainValueError("Diagnosis Tool Gateway result hash or size does not match")
    try:
        payload, args = result.result(), call.arguments()
    except (json.JSONDecodeError, RecursionError):
        raise InvalidDomainValueError("Diagnosis Tool Gateway result JSON is invalid") from None
    if not isinstance(payload, dict):
        raise InvalidDomainValueError("Diagnosis Tool Gateway result JSON is invalid")
    for source_type, (tool, source) in PRODUCTION_EVIDENCE_SOURCES.items():
        if call.tool_name == tool and (
            payload.get("source"),
            payload.get("schema_version"),
            payload.get("query"),
        ) == (source, "1.0.0", args):
            return source_type, source, payload, args
    raise InvalidDomainValueError("Diagnosis Tool Gateway result has no matching query or schema")


def _project(
    source_type: EvidenceSourceType, source: str, payload: dict[str, Any], args: dict[str, Any]
) -> tuple[dict[str, Any], QualitySignals]:
    projected: dict[str, Any] = {"schema_version": "1.0.0", "source": source}
    count = 0
    for name, fields in _ROW_FIELDS[source_type].items():
        rows = payload.get(name)
        if not isinstance(rows, list) or len(rows) > 1000:
            raise InvalidDomainValueError("Diagnosis Tool Gateway result has invalid rows")
        result = []
        for row in rows:
            if not isinstance(row, dict):
                raise InvalidDomainValueError("Diagnosis Tool Gateway result row is invalid")
            selected = {field: row[field] for field in fields if field in row}
            if any(type(value) not in (str, int, float) for value in selected.values()):
                raise InvalidDomainValueError("Diagnosis Tool Gateway result field is invalid")
            result.append(selected)
        projected[name] = result
        count += len(rows)
    if source_type is EvidenceSourceType.METRIC:
        projected["query"] = {"metric": args.get("metric")}
    if source_type is EvidenceSourceType.TOPOLOGY:
        return projected, QualitySignals(True, True, count)
    complete = payload.get("complete_window")
    dropped = payload.get("records_dropped")
    if type(complete) is not bool or type(dropped) is not int or not 0 <= dropped <= 100_000_000:
        raise InvalidDomainValueError("Diagnosis Tool Gateway result coverage is invalid")
    projected.update(complete_window=complete, records_dropped=dropped)
    return projected, QualitySignals(True, complete, count, records_dropped=dropped)


def _text_values(value: Any) -> Iterator[str]:
    if isinstance(value, str) and value:
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _text_values(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _text_values(item)


def _bound_messages(payload: dict[str, Any]) -> None:
    for collection, field in (("records", "message"), ("spans", "operation")):
        for row in payload.get(collection, []):
            if field in row:
                row[field] = row[field].encode()[:_MAX_TEXT_BYTES].decode(errors="ignore")


def _observation_window(
    source: EvidenceSourceType, args: dict[str, Any], observed: datetime
) -> tuple[datetime, datetime]:
    if source is EvidenceSourceType.TOPOLOGY:
        return observed, observed
    try:
        lower = as_utc(datetime.fromisoformat(args["start"]))
        upper = as_utc(datetime.fromisoformat(args["end"]))
    except (KeyError, TypeError, ValueError, OverflowError):
        raise InvalidDomainValueError("Diagnosis query observation window is invalid") from None
    if not lower < upper <= observed:
        raise InvalidDomainValueError("Diagnosis query observation window is invalid")
    return lower, upper
