"""Create-only PostgreSQL Artifact objects with authenticated encryption."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from secrets import token_bytes

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from agentops_incident_commander.domain import (
    Artifact,
    ArtifactAlreadyExistsError,
    ArtifactContent,
    ArtifactExpiredError,
    ArtifactId,
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactUnavailableError,
    IncidentId,
    InvalidDomainValueError,
    OpaqueIdentifier,
    Permission,
    Principal,
    require_authenticated,
    require_permission,
)
from agentops_incident_commander.domain.artifacts import POSTGRES_ARTIFACT_LOCATOR_PREFIX

from .artifact_metadata import decode_artifact_metadata, encode_artifact_metadata
from .checkpoints import checkpoint_connection_url

MAX_POSTGRES_ARTIFACT_BYTES = 16 * 1024 * 1024
_DEFAULT_MAX_BYTES = 512 * 1024
_MAX_METADATA_BYTES = 4096
_INSERT = text(
    "INSERT INTO artifact_objects "
    "(id, tenant_id, incident_id, key_id, nonce, ciphertext, metadata_json) "
    "VALUES (:id, :tenant_id, :incident_id, :key_id, :nonce, :ciphertext, :metadata_json) "
    "ON CONFLICT (id) DO NOTHING RETURNING id"
)
_READ = text(
    "SELECT key_id, nonce, ciphertext, metadata_json FROM artifact_objects "
    "WHERE id = :id AND tenant_id = :tenant_id AND incident_id = :incident_id"
)


class PostgresArtifactStorage:
    """Encrypt bytes before SQL storage and authenticate metadata on every read."""

    def __init__(
        self,
        engine: Engine,
        *,
        keys: Mapping[OpaqueIdentifier, bytes],
        write_key: OpaqueIdentifier,
        max_artifact_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> None:
        ring = dict(keys)
        if (
            not 1 <= len(ring) <= 16
            or not isinstance(write_key, OpaqueIdentifier)
            or write_key not in ring
            or any(
                not isinstance(key, OpaqueIdentifier)
                or type(secret) is not bytes
                or len(secret) != 32
                for key, secret in ring.items()
            )
            or len({key.value for key in ring}) != len(ring)
            or len(set(ring.values())) != len(ring)
        ):
            raise InvalidDomainValueError("artifact encryption key ring is invalid")
        if (
            type(max_artifact_bytes) is not int
            or not 1 <= max_artifact_bytes <= MAX_POSTGRES_ARTIFACT_BYTES
        ):
            raise InvalidDomainValueError("PostgreSQL artifact byte limit is invalid")
        self._engine = engine
        self._write_key = write_key.value
        self._keys = {key.value: AESGCM(secret) for key, secret in ring.items()}
        self._max_artifact_bytes = max_artifact_bytes

    @staticmethod
    def locator(artifact_id: ArtifactId) -> str:
        return POSTGRES_ARTIFACT_LOCATOR_PREFIX + artifact_id.value

    def store(self, artifact: Artifact, content: bytes) -> Artifact:
        if artifact.locator != self.locator(artifact.id) or not artifact.encrypted:
            raise InvalidDomainValueError(
                "artifact metadata does not describe encrypted PostgreSQL storage"
            )
        if not isinstance(content, bytes) or len(content) > self._max_artifact_bytes:
            raise InvalidDomainValueError(
                "PostgreSQL artifact content exceeds the configured byte limit"
            )
        _verify_content(artifact, content)
        metadata = encode_artifact_metadata(artifact)
        if len(metadata) > _MAX_METADATA_BYTES:
            raise InvalidDomainValueError("PostgreSQL artifact metadata exceeds the byte limit")
        nonce = token_bytes(12)
        ciphertext = self._keys[self._write_key].encrypt(
            nonce, content, _aad(self._write_key, metadata)
        )
        try:
            with self._engine.begin() as connection:
                inserted = connection.scalar(
                    _INSERT,
                    {
                        "id": artifact.id.value,
                        "tenant_id": artifact.tenant_id.value,
                        "incident_id": artifact.incident_id.value,
                        "key_id": self._write_key,
                        "nonce": nonce,
                        "ciphertext": ciphertext,
                        "metadata_json": metadata.decode("utf-8"),
                    },
                )
        except SQLAlchemyError:
            raise ArtifactUnavailableError("PostgreSQL artifact write unavailable") from None
        if inserted is None:
            raise ArtifactAlreadyExistsError("artifact identity already exists")
        return artifact

    def retrieve(
        self,
        artifact_id: ArtifactId,
        *,
        incident_id: IncidentId,
        principal: Principal | None,
        at: datetime,
    ) -> ArtifactContent:
        principal = require_authenticated(principal)
        require_permission(principal, Permission.EVIDENCE_READ, tenant_id=principal.tenant_id)
        try:
            with self._engine.connect() as connection:
                row = connection.execute(
                    _READ,
                    {
                        "id": artifact_id.value,
                        "tenant_id": principal.tenant_id.value,
                        "incident_id": incident_id.value,
                    },
                ).one_or_none()
        except SQLAlchemyError:
            raise ArtifactUnavailableError("PostgreSQL artifact read unavailable") from None
        if row is None:
            raise ArtifactNotFoundError("artifact does not exist in the requested scope")

        key_id, nonce, ciphertext, metadata_json = row
        if (
            not isinstance(key_id, str)
            or not isinstance(nonce, bytes)
            or len(nonce) != 12
            or not isinstance(ciphertext, bytes)
            or not isinstance(metadata_json, str)
        ):
            raise ArtifactIntegrityError("PostgreSQL artifact record has invalid fields")
        metadata = metadata_json.encode("utf-8")
        artifact = decode_artifact_metadata(metadata)
        if (
            artifact.id != artifact_id
            or artifact.tenant_id != principal.tenant_id
            or artifact.incident_id != incident_id
            or artifact.locator != self.locator(artifact_id)
            or not artifact.encrypted
            or artifact.size_bytes > self._max_artifact_bytes
            or len(ciphertext) != artifact.size_bytes + 16
            or encode_artifact_metadata(artifact) != metadata
        ):
            raise ArtifactIntegrityError(
                "PostgreSQL artifact metadata does not match its scope or size"
            )
        key = self._keys.get(key_id)
        if key is None:
            raise ArtifactUnavailableError("artifact decryption key is unavailable")
        try:
            content = key.decrypt(nonce, ciphertext, _aad(key_id, metadata))
        except (InvalidTag, ValueError):
            raise ArtifactIntegrityError("PostgreSQL artifact authentication failed") from None
        if artifact.is_expired(at=at):
            raise ArtifactExpiredError("artifact content has expired")
        _verify_content(artifact, content)
        return ArtifactContent(artifact, content)


@contextmanager
def open_postgres_artifact_storage(
    database_url: str,
    *,
    keys: Mapping[OpaqueIdentifier, bytes],
    write_key: OpaqueIdentifier,
    max_artifact_bytes: int = _DEFAULT_MAX_BYTES,
) -> Iterator[PostgresArtifactStorage]:
    """Own a separate bounded sync pool for the storage port's thread callers."""
    conninfo = checkpoint_connection_url(database_url)
    engine = create_engine(
        make_url(conninfo).set(drivername="postgresql+psycopg"),
        pool_size=4,
        max_overflow=0,
        pool_timeout=5,
        hide_parameters=True,
        connect_args={
            "connect_timeout": 5,
            "options": "-c statement_timeout=5000 -c lock_timeout=5000",
        },
    )
    try:
        yield PostgresArtifactStorage(
            engine, keys=keys, write_key=write_key, max_artifact_bytes=max_artifact_bytes
        )
    finally:
        engine.dispose()


def _aad(key_id: str, metadata: bytes) -> bytes:
    return b"agentops/postgres-artifact/v1\x00" + key_id.encode() + b"\x00" + metadata


def _verify_content(artifact: Artifact, content: bytes) -> None:
    if (
        artifact.size_bytes != len(content)
        or artifact.content_hash.value != sha256(content).hexdigest()
    ):
        raise ArtifactIntegrityError("artifact content does not match declared size and hash")
