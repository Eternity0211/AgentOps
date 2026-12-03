"""Real PostgreSQL verification for production readiness and migration authority."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.community.postgres import PostgresContainer

from agentops_incident_commander.apps.config import DatabaseSettings
from agentops_incident_commander.apps.database_runtime import (
    RUNTIME_ROLE,
    check_database_connection,
    migrate_control_plane,
    probe_database,
)
from agentops_incident_commander.domain import (
    ActorId,
    Artifact,
    ArtifactAlreadyExistsError,
    ArtifactExpiredError,
    ArtifactId,
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactUnavailableError,
    AuthenticationError,
    Incident,
    IncidentId,
    IncidentSeverity,
    OpaqueIdentifier,
    Principal,
    RedactionStatus,
    RetentionClass,
    Role,
    Sha256Digest,
    TenantId,
)
from agentops_incident_commander.infrastructure.checkpoints import (
    checkpoint_connection_url,
    postgres_diagnosis_checkpointer,
)
from agentops_incident_commander.infrastructure.persistence.repositories import IncidentRepository
from agentops_incident_commander.infrastructure.postgres_artifacts import (
    PostgresArtifactStorage,
    open_postgres_artifact_storage,
)

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    """Use the same PostgreSQL major and pgvector image as production composition."""
    with PostgresContainer("pgvector/pgvector:0.8.6-pg18", driver="asyncpg") as postgres:
        yield (
            make_url(postgres.get_connection_url())
            .set(host="127.0.0.1")
            .render_as_string(hide_password=False)
        )


async def _create_runtime_role(owner_url: str, password: str) -> None:
    engine = create_async_engine(owner_url)
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                f"CREATE ROLE {RUNTIME_ROLE} LOGIN PASSWORD '{password}' "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
            )
    finally:
        await engine.dispose()


async def _assert_runtime_authority(owner_url: str, runtime_url: str) -> None:
    owner = create_async_engine(owner_url)
    runtime = create_async_engine(runtime_url)
    try:
        async with owner.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            assert isinstance(revision, str) and revision
            privileges = (
                await connection.execute(
                    text(
                        "SELECT has_table_privilege(:role, 'incidents', 'SELECT'), "
                        "has_table_privilege(:role, 'incidents', 'INSERT'), "
                        "has_table_privilege(:role, 'audit_events', 'INSERT'), "
                        "has_table_privilege(:role, 'audit_events', 'UPDATE'), "
                        "has_table_privilege(:role, 'audit_events', 'DELETE'), "
                        "has_table_privilege(:role, 'audit_tenant_sequences', 'UPDATE'), "
                        "has_table_privilege(:role, 'checkpoint_migrations', 'SELECT'), "
                        "has_table_privilege(:role, 'checkpoint_migrations', 'UPDATE'), "
                        "has_table_privilege(:role, 'model_call_budget_reservations', 'INSERT'), "
                        "has_table_privilege(:role, 'model_call_budget_reservations', 'UPDATE'), "
                        "has_table_privilege(:role, 'diagnosis_plan_effects', 'SELECT'), "
                        "has_table_privilege(:role, 'diagnosis_plan_effects', 'INSERT'), "
                        "has_table_privilege(:role, 'diagnosis_plan_effects', 'UPDATE'), "
                        "has_table_privilege(:role, 'diagnosis_plan_effects', 'DELETE'), "
                        "has_table_privilege(:role, 'artifact_objects', 'SELECT'), "
                        "has_table_privilege(:role, 'artifact_objects', 'INSERT'), "
                        "has_table_privilege(:role, 'artifact_objects', 'UPDATE'), "
                        "has_table_privilege(:role, 'artifact_objects', 'DELETE'), "
                        "has_table_privilege(:role, 'artifact_objects', 'TRUNCATE'), "
                        "has_schema_privilege(:role, 'public', 'CREATE')"
                    ),
                    {"role": RUNTIME_ROLE},
                )
            ).one()
            assert tuple(privileges[:14]) == (
                True,
                True,
                True,
                False,
                False,
                False,
                True,
                False,
                True,
                False,
                True,
                True,
                False,
                False,
            )
            assert tuple(privileges[14:]) == (True, True, False, False, False, False)

        async with runtime.connect() as connection:
            assert await connection.scalar(text("SELECT 1")) == 1
            with pytest.raises(DBAPIError):
                await connection.execute(text("CREATE TABLE forbidden_runtime_ddl(id integer)"))
    finally:
        await runtime.dispose()
        await owner.dispose()


async def _assert_checkpoint_restores_as_runtime(runtime_url: str) -> None:
    connection_url = checkpoint_connection_url(runtime_url)
    checkpoint = empty_checkpoint()
    async with postgres_diagnosis_checkpointer(connection_url, initialize_schema=False) as saver:
        stored = await saver.aput(
            {"configurable": {"thread_id": "production-runtime-restore", "checkpoint_ns": ""}},
            checkpoint,
            {"source": "input", "step": -1, "parents": {}},
            {},
        )

    async with postgres_diagnosis_checkpointer(connection_url, initialize_schema=False) as saver:
        restored = await saver.aget_tuple(stored)
    assert restored is not None
    assert restored.checkpoint["id"] == checkpoint["id"]


def test_production_migration_and_runtime_readiness(postgres_url: str) -> None:
    """The one-shot owner path leaves only the reviewed runtime database authority."""
    runtime_password = f"runtime-{uuid4().hex}"
    asyncio.run(_create_runtime_role(postgres_url, runtime_password))

    migrate_control_plane(DatabaseSettings(postgres_url), repository_root=ROOT)
    migrate_control_plane(DatabaseSettings(postgres_url), repository_root=ROOT)

    runtime_url = (
        make_url(postgres_url)
        .set(
            username=RUNTIME_ROLE,
            password=runtime_password,
        )
        .render_as_string(hide_password=False)
    )
    asyncio.run(_assert_runtime_authority(postgres_url, runtime_url))
    _assert_encrypted_artifacts(postgres_url, runtime_url)
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(_assert_checkpoint_restores_as_runtime(runtime_url))
    asyncio.run(check_database_connection(runtime_url, timeout_seconds=15))
    assert asyncio.run(probe_database(runtime_url, timeout_seconds=15)) is True


async def _seed_artifact_incident(runtime_url: str, incident: Incident) -> None:
    engine = create_async_engine(runtime_url)
    try:
        async with async_sessionmaker(engine).begin() as session:
            await IncidentRepository(session).add(incident)
    finally:
        await engine.dispose()


async def _corrupt_artifact_objects(
    owner_url: str,
    runtime_url: str,
    artifact_id: ArtifactId,
    changed_id: ArtifactId,
    content: bytes,
) -> None:
    runtime = create_async_engine(runtime_url)
    owner = create_async_engine(owner_url)
    try:
        async with runtime.connect() as connection:
            with pytest.raises(DBAPIError, match="permission denied"):
                await connection.execute(text("DELETE FROM artifact_objects"))
        async with owner.begin() as connection:
            stored = await connection.scalar(
                text("SELECT ciphertext FROM artifact_objects WHERE id = :id"),
                {"id": artifact_id.value},
            )
            assert isinstance(stored, bytes) and content not in stored
            await connection.execute(
                text(
                    "UPDATE artifact_objects "
                    "SET ciphertext = set_byte(ciphertext, 0, get_byte(ciphertext, 0) # 1) "
                    "WHERE id = :id"
                ),
                {"id": artifact_id.value},
            )
            await connection.execute(
                text(
                    "UPDATE artifact_objects "
                    "SET metadata_json = replace(metadata_json, :before, :after) WHERE id = :id"
                ),
                {"id": changed_id.value, "before": "application/json", "after": "text/plain"},
            )
    finally:
        await runtime.dispose()
        await owner.dispose()


def _assert_encrypted_artifacts(owner_url: str, runtime_url: str) -> None:
    now = datetime.now(UTC)
    tenant = TenantId("artifact-tenant")
    incident = Incident.open(
        IncidentId("artifact-incident"), tenant, IncidentSeverity.SEV2, "orders", opened_at=now
    )
    asyncio.run(_seed_artifact_incident(runtime_url, incident))
    viewer = Principal(ActorId("artifact-reader"), tenant, frozenset({Role.VIEWER}))
    foreign = replace(viewer, tenant_id=TenantId("foreign-tenant"))
    content = b'{"observations":["bounded production telemetry"]}'
    identifier = ArtifactId("postgres-artifact-fixture")
    old_key = OpaqueIdentifier("read-key-old")
    new_key = OpaqueIdentifier("read-key-current")
    keys = {old_key: b"a" * 32, new_key: b"b" * 32}
    artifact = Artifact(
        id=identifier,
        tenant_id=tenant,
        incident_id=incident.id,
        locator=PostgresArtifactStorage.locator(identifier),
        media_type="application/json",
        content_schema_version="1.0.0",
        content_hash=Sha256Digest(sha256(content).hexdigest()),
        size_bytes=len(content),
        retention_class=RetentionClass.TRANSIENT,
        created_at=now,
        expires_at=now + timedelta(hours=1),
        redaction_status=RedactionStatus.REDACTED,
        encrypted=True,
    )
    with open_postgres_artifact_storage(runtime_url, keys=keys, write_key=old_key) as old_store:
        assert old_store.store(artifact, content) == artifact
        with pytest.raises(ArtifactAlreadyExistsError):
            old_store.store(artifact, content)
        with pytest.raises(ArtifactIntegrityError):
            old_store.store(artifact, b"wrong bytes")

    with open_postgres_artifact_storage(runtime_url, keys=keys, write_key=new_key) as replacement:
        stored = replacement.retrieve(identifier, incident_id=incident.id, principal=viewer, at=now)
        assert (stored.artifact, stored.content) == (artifact, content)
        with pytest.raises(ArtifactNotFoundError):
            replacement.retrieve(identifier, incident_id=incident.id, principal=foreign, at=now)
        with pytest.raises(ArtifactNotFoundError):
            replacement.retrieve(
                identifier, incident_id=IncidentId("unknown-incident"), principal=viewer, at=now
            )
        with pytest.raises(AuthenticationError):
            replacement.retrieve(identifier, incident_id=incident.id, principal=None, at=now)
        with pytest.raises(ArtifactExpiredError):
            replacement.retrieve(
                identifier, incident_id=incident.id, principal=viewer, at=now + timedelta(hours=1)
            )

        rotated_id = ArtifactId("rotated-artifact-fixture")
        rotated = replace(artifact, id=rotated_id, locator=replacement.locator(rotated_id))
        gate = Barrier(2, timeout=5)

        def concurrent_create(_: int) -> bool:
            gate.wait()
            try:
                replacement.store(rotated, content)
            except ArtifactAlreadyExistsError:
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as executor:
            assert sorted(executor.map(concurrent_create, range(2))) == [False, True]

    with open_postgres_artifact_storage(
        runtime_url, keys={new_key: keys[new_key]}, write_key=new_key
    ) as current:
        assert (
            current.retrieve(rotated_id, incident_id=incident.id, principal=viewer, at=now).content
            == content
        )
        with pytest.raises(ArtifactUnavailableError, match="key is unavailable"):
            current.retrieve(identifier, incident_id=incident.id, principal=viewer, at=now)

    asyncio.run(_corrupt_artifact_objects(owner_url, runtime_url, identifier, rotated_id, content))
    with open_postgres_artifact_storage(runtime_url, keys=keys, write_key=new_key) as verifier:
        for broken_id in (identifier, rotated_id):
            with pytest.raises(ArtifactIntegrityError, match="authentication failed"):
                verifier.retrieve(broken_id, incident_id=incident.id, principal=viewer, at=now)
