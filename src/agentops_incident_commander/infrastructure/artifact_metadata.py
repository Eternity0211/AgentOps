"""Canonical metadata codec shared by the immutable Artifact backends."""

import json
from datetime import datetime

from agentops_incident_commander.domain import (
    Artifact,
    ArtifactId,
    ArtifactIntegrityError,
    IncidentId,
    RedactionStatus,
    RetentionClass,
    Sha256Digest,
    TenantId,
)


def encode_artifact_metadata(artifact: Artifact) -> bytes:
    document = {
        "content_hash": artifact.content_hash.value,
        "content_schema_version": artifact.content_schema_version,
        "created_at": artifact.created_at.isoformat(),
        "encrypted": artifact.encrypted,
        "expires_at": artifact.expires_at.isoformat() if artifact.expires_at else None,
        "id": artifact.id.value,
        "incident_id": artifact.incident_id.value,
        "locator": artifact.locator,
        "media_type": artifact.media_type,
        "metadata_schema_version": artifact.metadata_schema_version,
        "redaction_status": artifact.redaction_status.value,
        "retention_class": artifact.retention_class.value,
        "size_bytes": artifact.size_bytes,
        "tenant_id": artifact.tenant_id.value,
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")


def decode_artifact_metadata(content: bytes) -> Artifact:
    try:
        raw = json.loads(content)
        if not isinstance(raw, dict):
            raise TypeError
        return Artifact(
            id=ArtifactId(raw["id"]),
            tenant_id=TenantId(raw["tenant_id"]),
            incident_id=IncidentId(raw["incident_id"]),
            locator=raw["locator"],
            media_type=raw["media_type"],
            content_schema_version=raw["content_schema_version"],
            content_hash=Sha256Digest(raw["content_hash"]),
            size_bytes=raw["size_bytes"],
            retention_class=RetentionClass(raw["retention_class"]),
            created_at=datetime.fromisoformat(raw["created_at"]),
            expires_at=(
                datetime.fromisoformat(raw["expires_at"]) if raw["expires_at"] is not None else None
            ),
            redaction_status=RedactionStatus(raw["redaction_status"]),
            encrypted=raw["encrypted"],
            metadata_schema_version=raw["metadata_schema_version"],
        )
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise ArtifactIntegrityError("artifact metadata failed validation") from None
