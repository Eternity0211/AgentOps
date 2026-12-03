"""Content-free database readiness and owner-only migration process boundaries."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Callable, Coroutine, Mapping, Sequence
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from .config import ConfigurationError, DatabaseSettings

RUNTIME_ROLE = "agentops_runtime"
DATABASE_PLACEHOLDER = ':"database_name"'
PSQL_PREAMBLE = "\\set ON_ERROR_STOP on"
DEFAULT_TIMEOUT_SECONDS = 3.0

DatabaseProbe = Callable[[], Coroutine[object, object, bool]]
EngineFactory = Callable[[str], AsyncEngine]
MigrationRunner = Callable[[str, Path], None]
CheckpointSetup = Callable[[str], Coroutine[object, object, None]]
GrantRunner = Callable[[str, Path], Coroutine[object, object, None]]


def _engine(database_url: str) -> AsyncEngine:
    return create_async_engine(database_url, poolclass=NullPool, pool_pre_ping=True)


async def check_database_connection(
    database_url: str,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    engine_factory: EngineFactory = _engine,
) -> None:
    """Perform one bounded database round trip and propagate the internal failure."""
    engine = engine_factory(database_url)
    try:
        async with asyncio.timeout(timeout_seconds):
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
    finally:
        await engine.dispose()


async def probe_database(
    database_url: str,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    engine_factory: EngineFactory = _engine,
) -> bool:
    """Return only dependency availability; never expose connection diagnostics."""
    try:
        await check_database_connection(
            database_url,
            timeout_seconds=timeout_seconds,
            engine_factory=engine_factory,
        )
    except (Exception, asyncio.CancelledError):
        return False
    return True


def database_probe(database_url: str) -> DatabaseProbe:
    """Bind a database URL without exposing it through the HTTP health response."""

    async def probe() -> bool:
        return await probe_database(database_url)

    return probe


def _quote_identifier(value: str) -> str:
    if not value or "\x00" in value:
        raise RuntimeError("database identity is invalid")
    return '"' + value.replace('"', '""') + '"'


def render_runtime_grants(source: str, database_name: str) -> str:
    """Convert the reviewed psql script into one fixed-role transactional SQL batch."""
    lines = source.splitlines()
    if not lines or lines[0].strip() != PSQL_PREAMBLE:
        raise RuntimeError("runtime grant script preamble is invalid")
    body = "\n".join(lines[1:]).strip()
    if (
        body.count(DATABASE_PLACEHOLDER) != 2
        or RUNTIME_ROLE not in body
        or any(line.lstrip().startswith("\\") for line in body.splitlines())
    ):
        raise RuntimeError("runtime grant script contract is invalid")
    return body.replace(DATABASE_PLACEHOLDER, _quote_identifier(database_name))


async def apply_runtime_grants(
    database_url: str,
    script_path: Path,
    *,
    engine_factory: EngineFactory = _engine,
) -> None:
    """Require the deployment-owned runtime Role and apply grants atomically."""
    try:
        source = script_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RuntimeError("runtime grant script cannot be read") from exc
    engine = engine_factory(database_url)
    try:
        async with engine.begin() as connection:
            role_exists = await connection.scalar(
                text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :role_name)"),
                {"role_name": RUNTIME_ROLE},
            )
            if role_exists is not True:
                raise RuntimeError("required runtime role is absent")
            database_name = await connection.scalar(text("SELECT current_database()"))
            if not isinstance(database_name, str):
                raise RuntimeError("database identity is unavailable")
            sql = render_runtime_grants(source, database_name)
            raw_connection = await connection.get_raw_connection()
            driver_connection = raw_connection.driver_connection
            if driver_connection is None:
                raise RuntimeError("database driver connection is unavailable")
            await driver_connection.execute(sql)
    finally:
        await engine.dispose()


def run_alembic_upgrade(database_url: str, repository_root: Path) -> None:
    """Upgrade the exact repository migration tree with an owner connection."""
    configuration = Config(str(repository_root / "alembic.ini"))
    configuration.set_main_option("script_location", str(repository_root / "migrations"))
    configuration.set_main_option("prepend_sys_path", str(repository_root / "src"))
    configuration.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(configuration, "head")


async def _provision_checkpoints(database_url: str) -> None:
    # Readiness loads this module too. Only the migration process needs LangGraph.
    from agentops_incident_commander.infrastructure.checkpoints import provision_checkpoint_schema

    await provision_checkpoint_schema(database_url)


def migrate_control_plane(
    settings: DatabaseSettings,
    *,
    repository_root: Path,
    migration_runner: MigrationRunner = run_alembic_upgrade,
    checkpoint_setup: CheckpointSetup = _provision_checkpoints,
    grant_runner: GrantRunner = apply_runtime_grants,
) -> None:
    """Run schema upgrade and post-migration runtime grants in strict order."""
    migration_runner(settings.database_url, repository_root)

    async def migrate_runtime_schema() -> None:
        await checkpoint_setup(settings.database_url)
        await grant_runner(
            settings.database_url,
            repository_root / "config" / "postgres" / "control-plane-runtime-grants.sql",
        )

    # psycopg async connections require a Selector event loop on Windows.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(migrate_runtime_schema())


def readiness_main(
    argv: Sequence[str] | None = None,
    *,
    environment: Mapping[str, str] | None = None,
) -> int:
    """Container health command for API/worker database dependencies."""
    if argv:
        raise SystemExit("agentops-database-ready accepts no arguments")
    try:
        settings = DatabaseSettings.load(os.environ if environment is None else environment)
        ready = asyncio.run(probe_database(settings.database_url))
    except ConfigurationError:
        ready = False
    print(
        "[database-readiness] ready" if ready else "[database-readiness] unavailable",
        file=sys.stdout if ready else sys.stderr,
    )
    return 0 if ready else 1


def migrate_main(
    argv: Sequence[str] | None = None,
    *,
    environment: Mapping[str, str] | None = None,
    repository_root: Path | None = None,
) -> int:
    """One-shot migration command with intentionally content-free failure output."""
    if argv:
        raise SystemExit("agentops-migrate accepts no arguments")
    try:
        settings = DatabaseSettings.load(os.environ if environment is None else environment)
        migrate_control_plane(
            settings,
            repository_root=Path.cwd() if repository_root is None else repository_root,
        )
    except Exception:
        print("[database-migration] failed", file=sys.stderr)
        return 1
    print("[database-migration] complete")
    return 0
