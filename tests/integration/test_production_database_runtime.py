"""Real PostgreSQL verification for production readiness and migration authority."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.community.postgres import PostgresContainer

from agentops_incident_commander.apps.config import DatabaseSettings
from agentops_incident_commander.apps.database_runtime import (
    RUNTIME_ROLE,
    check_database_connection,
    migrate_control_plane,
    probe_database,
)
from agentops_incident_commander.infrastructure.checkpoints import (
    checkpoint_connection_url,
    postgres_diagnosis_checkpointer,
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
                        "has_schema_privilege(:role, 'public', 'CREATE')"
                    ),
                    {"role": RUNTIME_ROLE},
                )
            ).one()
            assert tuple(privileges) == (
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
                False,
            )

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
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(_assert_checkpoint_restores_as_runtime(runtime_url))
    asyncio.run(check_database_connection(runtime_url, timeout_seconds=15))
    assert asyncio.run(probe_database(runtime_url, timeout_seconds=15)) is True
