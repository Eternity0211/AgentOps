"""Tests for production database readiness and migration authority."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any, cast

import pytest
from alembic import command as alembic_command
from alembic.config import Config
from sqlalchemy.pool import NullPool

from agentops_incident_commander.apps import database_runtime
from agentops_incident_commander.apps.config import DatabaseSettings

DATABASE_URL = "postgresql+asyncpg://owner:private-value@postgres/agentops"
GRANT_SCRIPT = r"""\set ON_ERROR_STOP on

REVOKE CREATE, TEMPORARY ON DATABASE :"database_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"database_name" TO agentops_runtime;
GRANT USAGE ON SCHEMA public TO agentops_runtime;
"""


class FakeResultConnection:
    def __init__(
        self,
        *,
        role_exists: object = True,
        database_name: object = "agentops",
        execute_error: Exception | None = None,
    ) -> None:
        self._values = iter((role_exists, database_name))
        self.driver_connection: FakeResultConnection | None = self
        self.execute_error = execute_error
        self.statements: list[str] = []

    async def execute(self, statement: object, parameters: object = None) -> object:
        del parameters
        if isinstance(statement, str):
            self.statements.append(statement)
            if self.execute_error is not None:
                raise self.execute_error
        return object()

    async def scalar(self, statement: object, parameters: object = None) -> object:
        del statement, parameters
        return next(self._values)

    async def get_raw_connection(self) -> FakeResultConnection:
        return self


class FakeContext(AbstractAsyncContextManager[FakeResultConnection]):
    def __init__(self, connection: FakeResultConnection, *, enter_error: Exception | None = None):
        self.connection = connection
        self.enter_error = enter_error
        self.exit_error: type[BaseException] | None = None

    async def __aenter__(self) -> FakeResultConnection:
        if self.enter_error is not None:
            raise self.enter_error
        return self.connection

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: object,
    ) -> bool | None:
        del exc, traceback
        self.exit_error = exc_type
        return None


class FakeEngine:
    def __init__(
        self,
        connection: FakeResultConnection,
        *,
        enter_error: Exception | None = None,
    ) -> None:
        self.context = FakeContext(connection, enter_error=enter_error)
        self.disposed = False

    def connect(self) -> FakeContext:
        return self.context

    def begin(self) -> FakeContext:
        return self.context

    async def dispose(self) -> None:
        self.disposed = True


@pytest.mark.anyio
async def test_probe_database_reports_success_and_disposes() -> None:
    connection = FakeResultConnection()
    engine = FakeEngine(connection)

    result = await database_runtime.probe_database(
        DATABASE_URL,
        engine_factory=cast(Any, lambda _: engine),
    )

    assert result is True
    assert engine.disposed is True


def test_default_engine_is_null_pool_and_pre_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = cast(Any, object())
    received: list[tuple[str, dict[str, object]]] = []

    def create(database_url: str, **kwargs: object) -> object:
        received.append((database_url, kwargs))
        return sentinel

    monkeypatch.setattr(database_runtime, "create_async_engine", create)

    assert database_runtime._engine(DATABASE_URL) is sentinel
    assert received == [
        (
            DATABASE_URL,
            {"poolclass": NullPool, "pool_pre_ping": True},
        )
    ]


def test_database_health_module_has_no_graph_or_checkpoint_import_side_effect() -> None:
    code = (
        "import sys; "
        "import agentops_incident_commander.apps.database_runtime; "
        "assert 'agentops_incident_commander.infrastructure.checkpoints' not in sys.modules; "
        "assert 'langgraph.checkpoint.postgres.aio' not in sys.modules"
    )

    result = subprocess.run(
        (sys.executable, "-c", code),
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.anyio
async def test_probe_database_hides_connection_failure_and_timeout() -> None:
    failed = FakeEngine(FakeResultConnection(), enter_error=RuntimeError("private-value"))

    async def slow_execute(statement: object, parameters: object = None) -> object:
        del statement, parameters
        await asyncio.sleep(1)
        return object()

    slow_connection = FakeResultConnection()
    slow_connection.execute = slow_execute  # type: ignore[method-assign]
    slow = FakeEngine(slow_connection)

    assert not await database_runtime.probe_database(
        DATABASE_URL,
        engine_factory=cast(Any, lambda _: failed),
    )
    assert not await database_runtime.probe_database(
        DATABASE_URL,
        timeout_seconds=0.001,
        engine_factory=cast(Any, lambda _: slow),
    )
    assert failed.disposed and slow.disposed


@pytest.mark.anyio
async def test_check_database_connection_propagates_internal_failure() -> None:
    engine = FakeEngine(FakeResultConnection(), enter_error=RuntimeError("database unavailable"))

    with pytest.raises(RuntimeError, match="database unavailable"):
        await database_runtime.check_database_connection(
            DATABASE_URL,
            engine_factory=cast(Any, lambda _: engine),
        )
    assert engine.disposed


def test_database_probe_binds_the_configured_database(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[str] = []

    async def probe(value: str, **_: object) -> bool:
        received.append(value)
        return True

    monkeypatch.setattr(database_runtime, "probe_database", probe)

    assert asyncio.run(database_runtime.database_probe(DATABASE_URL)()) is True
    assert received == [DATABASE_URL]


def test_render_runtime_grants_quotes_database_and_removes_psql_command() -> None:
    rendered = database_runtime.render_runtime_grants(GRANT_SCRIPT, 'tenant"db')

    assert "\\set" not in rendered
    assert 'DATABASE "tenant""db"' in rendered
    assert rendered.count("agentops_runtime") == 2


@pytest.mark.parametrize(
    "source",
    [
        "",
        "SELECT 1;",
        GRANT_SCRIPT.replace('DATABASE :"database_name"', "DATABASE missing", 1),
        GRANT_SCRIPT.replace("agentops_runtime", "another_role"),
        GRANT_SCRIPT + "\\echo unsafe\n",
    ],
)
def test_render_runtime_grants_rejects_unreviewed_contract(source: str) -> None:
    with pytest.raises(RuntimeError, match="grant script"):
        database_runtime.render_runtime_grants(source, "agentops")


def test_render_runtime_grants_rejects_invalid_database_identity() -> None:
    with pytest.raises(RuntimeError, match="database identity"):
        database_runtime.render_runtime_grants(GRANT_SCRIPT, "")
    with pytest.raises(RuntimeError, match="database identity"):
        database_runtime.render_runtime_grants(GRANT_SCRIPT, "bad\x00name")


@pytest.mark.anyio
async def test_apply_runtime_grants_executes_one_transactional_batch(tmp_path: Path) -> None:
    script = tmp_path / "grants.sql"
    script.write_text(GRANT_SCRIPT, encoding="utf-8")
    connection = FakeResultConnection()
    engine = FakeEngine(connection)

    await database_runtime.apply_runtime_grants(
        DATABASE_URL,
        script,
        engine_factory=cast(Any, lambda _: engine),
    )

    assert len(connection.statements) == 1
    assert 'DATABASE "agentops"' in connection.statements[0]
    assert engine.context.exit_error is None
    assert engine.disposed


@pytest.mark.anyio
async def test_apply_runtime_grants_requires_role_and_rolls_back_failure(tmp_path: Path) -> None:
    script = tmp_path / "grants.sql"
    script.write_text(GRANT_SCRIPT, encoding="utf-8")
    absent_connection = FakeResultConnection(role_exists=False)
    absent = FakeEngine(absent_connection)

    with pytest.raises(RuntimeError, match="role is absent"):
        await database_runtime.apply_runtime_grants(
            DATABASE_URL,
            script,
            engine_factory=cast(Any, lambda _: absent),
        )
    assert not absent_connection.statements
    assert absent.context.exit_error is RuntimeError
    assert absent.disposed

    failed_connection = FakeResultConnection(execute_error=RuntimeError("grant failed"))
    failed = FakeEngine(failed_connection)
    with pytest.raises(RuntimeError, match="grant failed"):
        await database_runtime.apply_runtime_grants(
            DATABASE_URL,
            script,
            engine_factory=cast(Any, lambda _: failed),
        )
    assert failed.context.exit_error is RuntimeError
    assert failed.disposed

    missing_driver_connection = FakeResultConnection()
    missing_driver_connection.driver_connection = None
    missing_driver = FakeEngine(missing_driver_connection)
    with pytest.raises(RuntimeError, match="driver connection is unavailable"):
        await database_runtime.apply_runtime_grants(
            DATABASE_URL,
            script,
            engine_factory=cast(Any, lambda _: missing_driver),
        )
    assert missing_driver.context.exit_error is RuntimeError
    assert missing_driver.disposed


@pytest.mark.anyio
async def test_apply_runtime_grants_refuses_unreadable_script_and_database_name(
    tmp_path: Path,
) -> None:
    with pytest.raises(RuntimeError, match="cannot be read"):
        await database_runtime.apply_runtime_grants(DATABASE_URL, tmp_path / "missing")

    script = tmp_path / "grants.sql"
    script.write_text(GRANT_SCRIPT, encoding="utf-8")
    connection = FakeResultConnection(database_name=None)
    engine = FakeEngine(connection)
    with pytest.raises(RuntimeError, match="identity is unavailable"):
        await database_runtime.apply_runtime_grants(
            DATABASE_URL,
            script,
            engine_factory=cast(Any, lambda _: engine),
        )
    assert engine.disposed


def test_run_alembic_upgrade_binds_repository_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[tuple[object, str]] = []
    monkeypatch.setattr(
        alembic_command,
        "upgrade",
        lambda configuration, revision: received.append((configuration, revision)),
    )

    database_runtime.run_alembic_upgrade(DATABASE_URL + "%25", Path("/app"))

    configuration, revision = received[0]
    assert isinstance(configuration, Config)
    assert revision == "head"
    script_location = configuration.get_main_option("script_location")
    assert script_location is not None
    assert Path(script_location) == Path("/app/migrations")
    assert configuration.get_main_option("sqlalchemy.url") == DATABASE_URL + "%25"


def test_migrate_control_plane_orders_schema_before_grants() -> None:
    calls: list[str] = []

    def migrate(database_url: str, root: Path) -> None:
        assert database_url == DATABASE_URL
        assert root == Path("/app")
        calls.append("migration")

    async def checkpoints(database_url: str) -> None:
        assert database_url == DATABASE_URL
        calls.append("checkpoints")

    async def grants(database_url: str, path: Path) -> None:
        assert database_url == DATABASE_URL
        assert path == Path("/app/config/postgres/control-plane-runtime-grants.sql")
        calls.append("grants")

    database_runtime.migrate_control_plane(
        DatabaseSettings(DATABASE_URL),
        repository_root=Path("/app"),
        migration_runner=migrate,
        checkpoint_setup=checkpoints,
        grant_runner=grants,
    )

    assert calls == ["migration", "checkpoints", "grants"]


def test_failed_checkpoint_migration_does_not_apply_runtime_grants() -> None:
    def migrate(_: str, __: Path) -> None:
        pass

    async def checkpoints(_: str) -> None:
        raise RuntimeError("checkpoint setup failed")

    async def grants(_: str, __: Path) -> None:
        pytest.fail("runtime grants must follow successful checkpoint setup")

    with pytest.raises(RuntimeError, match="checkpoint setup failed"):
        database_runtime.migrate_control_plane(
            DatabaseSettings(DATABASE_URL),
            repository_root=Path("/app"),
            migration_runner=migrate,
            checkpoint_setup=checkpoints,
            grant_runner=grants,
        )


def test_readiness_cli_is_content_free(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def ready(_: str, **__: object) -> bool:
        return True

    monkeypatch.setattr(database_runtime, "probe_database", ready)
    assert database_runtime.readiness_main(environment={"AGENTOPS_DATABASE_URL": DATABASE_URL}) == 0
    assert capsys.readouterr().out.strip() == "[database-readiness] ready"

    async def unavailable(_: str, **__: object) -> bool:
        return False

    monkeypatch.setattr(database_runtime, "probe_database", unavailable)
    assert database_runtime.readiness_main(environment={"AGENTOPS_DATABASE_URL": DATABASE_URL}) == 1
    captured = capsys.readouterr()
    assert captured.err.strip() == "[database-readiness] unavailable"
    assert "private-value" not in captured.err

    assert database_runtime.readiness_main(environment={}) == 1
    assert "unavailable" in capsys.readouterr().err

    monkeypatch.setattr(os, "environ", {"AGENTOPS_DATABASE_URL": DATABASE_URL})
    monkeypatch.setattr(database_runtime, "probe_database", ready)
    assert database_runtime.readiness_main() == 0
    assert "ready" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="accepts no arguments"):
        database_runtime.readiness_main(("unexpected",))


def test_migration_cli_reports_only_fixed_outcome(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    received: list[tuple[DatabaseSettings, Path]] = []

    def migrate(settings: DatabaseSettings, *, repository_root: Path) -> None:
        received.append((settings, repository_root))

    monkeypatch.setattr(database_runtime, "migrate_control_plane", migrate)
    assert (
        database_runtime.migrate_main(
            environment={"AGENTOPS_DATABASE_URL": DATABASE_URL},
            repository_root=tmp_path,
        )
        == 0
    )
    assert received == [(DatabaseSettings(DATABASE_URL), tmp_path)]
    assert capsys.readouterr().out.strip() == "[database-migration] complete"

    def fail(_: DatabaseSettings, *, repository_root: Path) -> None:
        del repository_root
        raise RuntimeError("private-value")

    monkeypatch.setattr(database_runtime, "migrate_control_plane", fail)
    assert database_runtime.migrate_main(environment={"AGENTOPS_DATABASE_URL": DATABASE_URL}) == 1
    captured = capsys.readouterr()
    assert captured.err.strip() == "[database-migration] failed"
    assert "private-value" not in captured.err
    assert database_runtime.migrate_main(environment={}) == 1
    assert "failed" in capsys.readouterr().err
    monkeypatch.setattr(os, "environ", {"AGENTOPS_DATABASE_URL": DATABASE_URL})
    assert database_runtime.migrate_main() == 1
    assert "failed" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="accepts no arguments"):
        database_runtime.migrate_main(("unexpected",))
