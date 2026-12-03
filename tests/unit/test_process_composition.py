"""Tests proving API and worker are independent fail-closed processes."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import signal
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import certifi
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentops_incident_commander.application import ControlPlaneObservation, ControlPlaneObserver
from agentops_incident_commander.application.investigation_job import InvestigationRunRequest
from agentops_incident_commander.application.job_worker import CancellationProbe, JobHandlerRegistry
from agentops_incident_commander.apps import api, config, worker
from agentops_incident_commander.apps.correlation import (
    IncidentCorrelationRuntime,
    compose_incident_correlation_runtime,
)
from agentops_incident_commander.domain import TenantId
from agentops_incident_commander.infrastructure.persistence import PostgresCorrelationLinkStore
from agentops_incident_commander.workflows import IncidentCorrelationWorkflow

DATABASE_URL = "postgresql+asyncpg://agentops:local-only@postgres/agentops"


def test_artifact_key_file_is_shared_by_process_settings_and_hidden(tmp_path: Path) -> None:
    key_file = tmp_path / "artifact-keys.json"
    encoded = "a" * 64
    key_file.write_text(
        json.dumps({"write_key": "current", "keys": {"current": encoded, "older": "b" * 64}}),
        encoding="utf-8",
    )
    environment = {
        "AGENTOPS_DATABASE_URL": DATABASE_URL,
        "AGENTOPS_WORKER_ID": "worker-1",
        "AGENTOPS_ARTIFACT_KEYS_FILE": str(key_file),
    }
    api_settings = config.ApiSettings.load(environment)
    worker_settings = config.WorkerSettings.load(environment)
    assert api_settings.artifacts is not None
    assert worker_settings.artifacts == api_settings.artifacts
    assert api_settings.artifacts.write_key.value == "current"
    assert encoded not in repr(api_settings.artifacts)


@pytest.mark.parametrize(
    "document",
    [
        "[]",
        '{"write_key":"current","write_key":"duplicate","keys":{}}',
        '{"write_key":"current","keys":{"current":"too-short"}}',
        json.dumps({"write_key": "missing", "keys": {"current": "a" * 64}}),
        json.dumps({"write_key": "current", "keys": {"current": "a" * 64, "older": "a" * 64}}),
    ],
)
def test_artifact_configuration_rejects_invalid_key_ring_without_echo(
    tmp_path: Path, document: str
) -> None:
    path = tmp_path / "artifact-keys.json"
    path.write_text(document, encoding="utf-8")
    with pytest.raises(config.ConfigurationError, match="invalid key ring") as failed:
        config.ArtifactSettings.load_optional({"AGENTOPS_ARTIFACT_KEYS_FILE": str(path)})
    assert document not in str(failed.value)


def test_artifact_keys_reject_inline_environment_values() -> None:
    with pytest.raises(config.ConfigurationError, match="must be supplied through"):
        config.ArtifactSettings.load_optional({"AGENTOPS_ARTIFACT_KEYS": "inline-value"})


def test_artifact_worker_refuses_to_start_without_key_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agentops_incident_commander.apps.worker.os.environ",
        {"AGENTOPS_DATABASE_URL": DATABASE_URL, "AGENTOPS_WORKER_ID": "worker-1"},
    )

    def unexpected(*_: object) -> Any:
        raise AssertionError("a runtime without Artifact configuration cannot start")

    with pytest.raises(config.ConfigurationError, match="requires a key file"):
        worker.main(artifact_investigation_runtime_factory=unexpected)


class ManagedObserver:
    def __init__(self, *, shutdown_error: Exception | None = None) -> None:
        self.values: list[ControlPlaneObservation] = []
        self.shutdown_calls = 0
        self.shutdown_error = shutdown_error

    def record(self, value: ControlPlaneObservation) -> None:
        self.values.append(value)

    async def shutdown(self) -> None:
        self.shutdown_calls += 1
        if self.shutdown_error is not None:
            raise self.shutdown_error


def test_worker_composes_transaction_owning_correlation_runtime() -> None:
    sessions = object()
    runtime = compose_incident_correlation_runtime(cast(Any, sessions))

    assert isinstance(runtime, IncidentCorrelationRuntime)
    assert isinstance(runtime.workflow, IncidentCorrelationWorkflow)
    assert isinstance(runtime.workflow._store, PostgresCorrelationLinkStore)


def test_api_settings_load_defaults_and_overrides() -> None:
    defaults = config.ApiSettings.load({"AGENTOPS_DATABASE_URL": DATABASE_URL})
    overridden = config.ApiSettings.load(
        {
            "AGENTOPS_DATABASE_URL": DATABASE_URL,
            "AGENTOPS_API_HOST": "127.0.0.1",
            "AGENTOPS_API_PORT": "8081",
        }
    )

    assert (defaults.host, defaults.port) == ("0.0.0.0", 8000)
    assert defaults.oidc is None
    assert (overridden.host, overridden.port) == ("127.0.0.1", 8081)


def test_api_settings_load_complete_oidc_boundary() -> None:
    settings = config.ApiSettings.load(
        {
            "AGENTOPS_DATABASE_URL": DATABASE_URL,
            "AGENTOPS_OIDC_ISSUER": "https://identity.example.test/realm",
            "AGENTOPS_OIDC_AUDIENCE": "agentops",
            "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT": "https://identity.example.test/authorize",
            "AGENTOPS_OIDC_TOKEN_ENDPOINT": "https://identity.example.test/token",
            "AGENTOPS_OIDC_JWKS_URL": "https://identity.example.test/jwks",
            "AGENTOPS_OIDC_CLIENT_ID": "agentops",
            "AGENTOPS_OIDC_CLIENT_SECRET": "s" * 32,
            "AGENTOPS_OIDC_REDIRECT_URI": "https://console.example.test/auth/callback",
            "AGENTOPS_OIDC_LOGIN_TTL_SECONDS": "120",
            "AGENTOPS_SESSION_TTL_SECONDS": "3600",
            "AGENTOPS_OIDC_CA_FILE": certifi.where(),
        }
    )
    assert settings.oidc is not None
    assert settings.oidc.client_id == "agentops"
    assert settings.oidc.client_secret == "s" * 32
    assert settings.oidc.login_ttl_seconds == 120
    assert settings.oidc.session_ttl_seconds == 3600
    assert settings.oidc.ca_file == certifi.where()


@pytest.mark.parametrize("value", ["relative-ca.pem", "missing-ca.pem"])
def test_oidc_ca_file_must_be_absolute_and_readable(tmp_path: Path, value: str) -> None:
    configured = value if value.startswith("relative") else str(tmp_path / value)
    with pytest.raises(config.ConfigurationError, match="AGENTOPS_OIDC_CA_FILE"):
        config.ApiSettings.load(
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_OIDC_ISSUER": "https://identity.example.test/realm",
                "AGENTOPS_OIDC_AUDIENCE": "agentops",
                "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT": "https://identity.example.test/authorize",
                "AGENTOPS_OIDC_TOKEN_ENDPOINT": "https://identity.example.test/token",
                "AGENTOPS_OIDC_JWKS_URL": "https://identity.example.test/jwks",
                "AGENTOPS_OIDC_CLIENT_ID": "agentops",
                "AGENTOPS_OIDC_REDIRECT_URI": "https://console.example.test/auth/callback",
                "AGENTOPS_OIDC_CA_FILE": configured,
            }
        )


@pytest.mark.parametrize("size", [0, 1_048_577])
def test_oidc_ca_file_size_is_bounded(tmp_path: Path, size: int) -> None:
    ca_file = tmp_path / "ca.pem"
    ca_file.write_bytes(b"x" * size)
    with pytest.raises(config.ConfigurationError, match="1 to 1048576 byte file"):
        config.ApiSettings.load(
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_OIDC_ISSUER": "https://identity.example.test/realm",
                "AGENTOPS_OIDC_AUDIENCE": "agentops",
                "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT": "https://identity.example.test/authorize",
                "AGENTOPS_OIDC_TOKEN_ENDPOINT": "https://identity.example.test/token",
                "AGENTOPS_OIDC_JWKS_URL": "https://identity.example.test/jwks",
                "AGENTOPS_OIDC_CLIENT_ID": "agentops",
                "AGENTOPS_OIDC_REDIRECT_URI": "https://console.example.test/auth/callback",
                "AGENTOPS_OIDC_CA_FILE": str(ca_file),
            }
        )


def test_process_settings_load_database_and_oidc_secrets_from_files(tmp_path: Path) -> None:
    database = tmp_path / "database-url"
    client_secret = tmp_path / "oidc-client-secret"
    database.write_text(DATABASE_URL + "\n", encoding="utf-8")
    client_secret.write_text("s" * 32 + "\n", encoding="utf-8")

    settings = config.ApiSettings.load(
        {
            "AGENTOPS_DATABASE_URL_FILE": str(database),
            "AGENTOPS_OIDC_ISSUER": "https://identity.example.test/realm",
            "AGENTOPS_OIDC_AUDIENCE": "agentops",
            "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT": "https://identity.example.test/authorize",
            "AGENTOPS_OIDC_TOKEN_ENDPOINT": "https://identity.example.test/token",
            "AGENTOPS_OIDC_JWKS_URL": "https://identity.example.test/jwks",
            "AGENTOPS_OIDC_CLIENT_ID": "agentops",
            "AGENTOPS_OIDC_CLIENT_SECRET_FILE": str(client_secret),
            "AGENTOPS_OIDC_REDIRECT_URI": "https://console.example.test/auth/callback",
        }
    )

    assert settings.database_url == DATABASE_URL
    assert settings.oidc is not None
    assert settings.oidc.client_secret == "s" * 32


@pytest.mark.parametrize(
    ("name", "payload", "message"),
    [
        ("missing", None, "cannot be read"),
        ("empty", b"", "1 to 4096 bytes"),
        ("oversized", b"x" * 4097, "1 to 4096 bytes"),
        ("invalid-utf8", b"\xff", "UTF-8 text"),
        ("blank", b" \n", "must not be empty"),
    ],
)
def test_database_secret_file_failures_are_content_free(
    tmp_path: Path, name: str, payload: bytes | None, message: str
) -> None:
    path = tmp_path / name
    if payload is not None:
        path.write_bytes(payload)

    with pytest.raises(config.ConfigurationError, match=message) as captured:
        config.ApiSettings.load({"AGENTOPS_DATABASE_URL_FILE": str(path)})

    assert DATABASE_URL not in str(captured.value)


def test_secret_file_settings_reject_relative_paths_and_direct_conflicts(tmp_path: Path) -> None:
    database = tmp_path / "database-url"
    database.write_text(DATABASE_URL, encoding="utf-8")

    with pytest.raises(config.ConfigurationError, match="mutually exclusive"):
        config.ApiSettings.load(
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_DATABASE_URL_FILE": str(database),
            }
        )
    with pytest.raises(config.ConfigurationError, match="absolute path"):
        config.ApiSettings.load({"AGENTOPS_DATABASE_URL_FILE": "relative/database-url"})


def test_worker_settings_load_typed_values() -> None:
    settings = config.WorkerSettings.load(
        {
            "AGENTOPS_DATABASE_URL": DATABASE_URL,
            "AGENTOPS_WORKER_ID": "worker-1",
            "AGENTOPS_WORKER_POLL_SECONDS": "0.25",
            "AGENTOPS_WORKER_LEASE_SECONDS": "45",
            "AGENTOPS_WORKER_INVESTIGATION_TENANT": "tenant-orders",
            "AGENTOPS_RECOVERY_MUTATION_ENABLED": "true",
            "AGENTOPS_RECOVERY_DISPATCH_TIMEOUT_SECONDS": "12.5",
        }
    )

    assert settings.worker_id == "worker-1"
    assert settings.poll_interval_seconds == 0.25
    assert settings.max_concurrency == 4
    assert settings.shutdown_grace_seconds == 30
    assert settings.lease_seconds == 45
    assert settings.investigation_tenant == TenantId("tenant-orders")
    assert settings.recovery_mutation_enabled is True
    assert settings.recovery_dispatch_timeout_seconds == 12.5


def test_worker_recovery_mutation_defaults_disabled() -> None:
    settings = config.WorkerSettings.load(
        {"AGENTOPS_DATABASE_URL": DATABASE_URL, "AGENTOPS_WORKER_ID": "worker-1"}
    )
    explicit = config.WorkerSettings.load(
        {
            "AGENTOPS_DATABASE_URL": DATABASE_URL,
            "AGENTOPS_WORKER_ID": "worker-1",
            "AGENTOPS_RECOVERY_MUTATION_ENABLED": "false",
        }
    )

    assert settings.recovery_mutation_enabled is False
    assert explicit.recovery_mutation_enabled is False
    assert settings.recovery_dispatch_timeout_seconds == 30
    assert settings.investigation_tenant is None


@pytest.mark.parametrize("value", ["", "  ", "tenant,other", "a" * 129])
def test_worker_settings_reject_invalid_investigation_scope(value: str) -> None:
    with pytest.raises(config.ConfigurationError, match="WORKER_INVESTIGATION_TENANT"):
        config.WorkerSettings.load(
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_WORKER_ID": "worker-1",
                "AGENTOPS_WORKER_INVESTIGATION_TENANT": value,
            }
        )


@pytest.mark.parametrize(
    ("loader", "environment", "message"),
    [
        (config.ApiSettings.load, {}, "AGENTOPS_DATABASE_URL is missing"),
        (
            config.ApiSettings.load,
            {"AGENTOPS_DATABASE_URL": "postgresql://unsafe"},
            r"must use postgresql\+asyncpg",
        ),
        (
            config.ApiSettings.load,
            {"AGENTOPS_DATABASE_URL": DATABASE_URL, "AGENTOPS_API_PORT": "nope"},
            "must be an integer",
        ),
        (
            config.ApiSettings.load,
            {"AGENTOPS_DATABASE_URL": DATABASE_URL, "AGENTOPS_API_PORT": "0"},
            "between 1 and 65535",
        ),
        (
            config.ApiSettings.load,
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_OIDC_ISSUER": "http://identity.example.test",
            },
            "AGENTOPS_OIDC_ISSUER must be a bounded HTTPS URL",
        ),
        (
            config.ApiSettings.load,
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_OIDC_ISSUER": "https://identity.example.test",
                "AGENTOPS_OIDC_CLIENT_SECRET": "short",
            },
            "CLIENT_SECRET must be between",
        ),
        (
            config.WorkerSettings.load,
            {"AGENTOPS_DATABASE_URL": DATABASE_URL},
            "AGENTOPS_WORKER_ID is missing",
        ),
        (
            config.WorkerSettings.load,
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_WORKER_ID": "worker-1",
                "AGENTOPS_WORKER_POLL_SECONDS": "never",
            },
            "must be numeric",
        ),
        (
            config.WorkerSettings.load,
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_WORKER_ID": "worker-1",
                "AGENTOPS_WORKER_POLL_SECONDS": "61",
            },
            "between 0.05 and 60",
        ),
        (
            config.WorkerSettings.load,
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_WORKER_ID": "worker-1",
                "AGENTOPS_WORKER_CONCURRENCY": "65",
            },
            "between 1 and 64",
        ),
        (
            config.WorkerSettings.load,
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_WORKER_ID": "worker-1",
                "AGENTOPS_WORKER_SHUTDOWN_GRACE_SECONDS": "0",
            },
            "between 0.1 and 300",
        ),
        (
            config.WorkerSettings.load,
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_WORKER_ID": "worker-1",
                "AGENTOPS_WORKER_LEASE_SECONDS": "2",
            },
            "between 3 and 300",
        ),
        (
            config.WorkerSettings.load,
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_WORKER_ID": "worker-1",
                "AGENTOPS_RECOVERY_MUTATION_ENABLED": "yes",
            },
            "must be true or false",
        ),
        (
            config.WorkerSettings.load,
            {
                "AGENTOPS_DATABASE_URL": DATABASE_URL,
                "AGENTOPS_WORKER_ID": "worker-1",
                "AGENTOPS_RECOVERY_DISPATCH_TIMEOUT_SECONDS": "301",
            },
            "between 0.1 and 300",
        ),
    ],
)
def test_process_settings_fail_closed(
    loader: Any, environment: dict[str, str], message: str
) -> None:
    with pytest.raises(config.ConfigurationError, match=message):
        loader(environment)


def test_api_exposes_health_without_worker_routes_or_tasks() -> None:
    settings = config.ApiSettings(DATABASE_URL, "127.0.0.1", 8000)
    app = api.create_app(settings)

    with TestClient(app) as client:
        response = client.get("/healthz")

    assert response.json() == {"status": "healthy", "role": "api"}
    assert app.state.process_role == "api"
    assert app.state.settings is settings
    assert all("worker" not in getattr(route, "path", "") for route in app.routes)


@pytest.mark.parametrize(("available", "status"), [(True, 200), (False, 503)])
def test_api_readiness_is_database_bound_and_content_free(available: bool, status: int) -> None:
    async def readiness() -> bool:
        return available

    app = api.create_app(
        config.ApiSettings(DATABASE_URL, "127.0.0.1", 8000),
        readiness_probe=readiness,
    )

    with TestClient(app) as client:
        response = client.get("/readyz")

    assert response.status_code == status
    assert response.json() == {
        "status": "ready" if available else "unavailable",
        "role": "api",
    }
    assert DATABASE_URL not in response.text


def test_api_composes_production_oidc_routes_when_fully_configured() -> None:
    oidc = config.OidcApiSettings(
        issuer="https://identity.example.test/realm",
        audience="agentops",
        authorization_endpoint="https://identity.example.test/authorize",
        token_endpoint="https://identity.example.test/token",
        jwks_url="https://identity.example.test/jwks",
        client_id="agentops",
        redirect_uri="https://console.example.test/auth/callback",
        client_secret=None,
        login_ttl_seconds=300,
        session_ttl_seconds=3600,
        ca_file=certifi.where(),
    )
    app = api.create_app(
        config.ApiSettings(DATABASE_URL, "127.0.0.1", 8000, oidc),
        session_factory=cast(Any, lambda: None),
    )
    paths = {
        getattr(child, "path", "")
        for route in app.routes
        for child in getattr(getattr(route, "original_router", None), "routes", [route])
    }
    assert {"/auth/login", "/auth/callback", "/auth/logout", "/api/v1/session"} <= paths


def test_api_owns_one_observer_for_its_lifespan() -> None:
    observer = ManagedObserver()
    app = api.create_app(
        config.ApiSettings(DATABASE_URL, "127.0.0.1", 8000),
        session_factory=cast(Any, lambda: None),
        control_plane_observer=observer,
    )

    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert app.state.control_plane_observer is observer
        assert observer.shutdown_calls == 0
    assert observer.shutdown_calls == 1


def test_api_main_loads_settings_and_runs_uvicorn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[FastAPI, str, int]] = []
    monkeypatch.setattr(
        "agentops_incident_commander.apps.api.os.environ",
        {"AGENTOPS_DATABASE_URL": DATABASE_URL},
    )
    monkeypatch.setattr(
        "agentops_incident_commander.apps.api.uvicorn.run",
        lambda app, host, port: calls.append((app, host, port)),
    )

    assert api.main() == 0
    assert calls[0][1:] == ("0.0.0.0", 8000)
    assert calls[0][0].state.process_role == "api"
    with pytest.raises(SystemExit, match="accepts no arguments"):
        api.main(("unexpected",))


@pytest.mark.anyio
async def test_worker_polls_and_stops_without_http() -> None:
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05)
    stop = asyncio.Event()
    calls = 0

    async def cancelled() -> bool:
        return False

    async def execute(_: worker.CancellationProbe, __: object) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            stop.set()

    async def source(_: int) -> tuple[worker.WorkItem, ...]:
        return (worker.WorkItem(cancelled, execute),)

    await worker.WorkerService(settings, source).run(stop)

    assert calls == 2
    assert "fastapi" not in inspect.getsource(worker)


@pytest.mark.anyio
async def test_worker_default_poller_and_pre_stopped_service_exit() -> None:
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05)
    stop = asyncio.Event()
    stop.set()
    observer = ManagedObserver()

    await worker.serve(settings, stop, control_plane_observer=observer)
    assert observer.shutdown_calls == 1


@pytest.mark.anyio
async def test_worker_registers_investigation_schema_only_with_injected_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = TenantId("tenant-orders")
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05, investigation_tenant=tenant)
    observer = ManagedObserver()
    registries: list[JobHandlerRegistry] = []

    class Runtime:
        async def run(
            self,
            _: InvestigationRunRequest,
            *,
            cancellation_requested: CancellationProbe,
            observer: ControlPlaneObserver,
        ) -> None:
            del cancellation_requested, observer
            return None

    class Source:
        def __init__(
            self,
            _: object,
            __: object,
            registry: JobHandlerRegistry,
            *,
            tenant_id: TenantId | None,
            **___: object,
        ) -> None:
            assert tenant_id == tenant
            registries.append(registry)

        async def __call__(self, _: int) -> tuple[object, ...]:
            return ()

    monkeypatch.setattr(worker, "PostgresLeasedWorkSource", Source)
    for runtime in (None, Runtime()):
        stop = asyncio.Event()
        stop.set()
        await worker.serve(
            settings,
            stop,
            control_plane_observer=observer,
            investigation_runtime=runtime,
        )

    assert [registry.schemas for registry in registries] == [
        (),
        (("workflow.investigate", "workflow/v1"),),
    ]


@pytest.mark.anyio
async def test_worker_owns_one_observer_for_handlers_and_fail_open_shutdown(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05)
    stop = asyncio.Event()
    observer = ManagedObserver(shutdown_error=RuntimeError("secret exporter shutdown detail"))
    created: list[tuple[str, object]] = []
    received: list[object] = []

    def create(*, service_name: str, environment: object) -> ManagedObserver:
        created.append((service_name, environment))
        return observer

    monkeypatch.setattr(worker, "create_control_plane_observer", create)

    async def cancelled() -> bool:
        return False

    async def execute(_: worker.CancellationProbe, selected: object) -> None:
        received.append(selected)
        stop.set()

    async def source(_: int) -> tuple[worker.WorkItem, ...]:
        return (worker.WorkItem(cancelled, execute),)

    caplog.set_level(
        logging.WARNING,
        logger="agentops.control_plane.process_observability",
    )
    await worker.serve(
        settings,
        stop,
        source=source,
        telemetry_environment={"OTEL_SDK_ENABLED": "false"},
    )

    assert created == [("agentops-worker", {"OTEL_SDK_ENABLED": "false"})]
    assert received == [observer]
    assert observer.shutdown_calls == 1
    event = json.loads(caplog.records[-1].message)
    assert event["event.name"] == "control_plane_observer_shutdown_failed"
    assert event["process.role"] == "worker"
    assert "secret exporter shutdown detail" not in caplog.text


@pytest.mark.anyio
async def test_worker_enforces_concurrency_and_checks_cancellation() -> None:
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05, 3, 1)
    stop = asyncio.Event()
    running = 0
    maximum = 0
    cancelled_handler_calls = 0
    supplied = False

    async def not_cancelled() -> bool:
        return False

    async def already_cancelled() -> bool:
        return True

    async def execute(_: worker.CancellationProbe, __: object) -> None:
        nonlocal running, maximum
        running += 1
        maximum = max(maximum, running)
        if maximum == 2:
            stop.set()
        await asyncio.sleep(0)
        running -= 1

    async def must_not_execute(_: worker.CancellationProbe, __: object) -> None:
        nonlocal cancelled_handler_calls
        cancelled_handler_calls += 1

    async def source(capacity: int) -> tuple[worker.WorkItem, ...]:
        nonlocal supplied
        assert capacity == 3
        if supplied:
            return ()
        supplied = True
        return (
            worker.WorkItem(not_cancelled, execute),
            worker.WorkItem(not_cancelled, execute),
            worker.WorkItem(already_cancelled, must_not_execute),
        )

    await worker.WorkerService(settings, source).run(stop)
    assert maximum == 2
    assert cancelled_handler_calls == 0


@pytest.mark.anyio
async def test_worker_does_not_claim_while_at_capacity() -> None:
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05, 1, 1)
    stop = asyncio.Event()
    source_calls = 0

    async def cancelled() -> bool:
        return False

    async def execute(_: worker.CancellationProbe, __: object) -> None:
        await asyncio.sleep(0.12)
        stop.set()

    async def source(_: int) -> tuple[worker.WorkItem, ...]:
        nonlocal source_calls
        source_calls += 1
        return (worker.WorkItem(cancelled, execute),)

    await worker.WorkerService(settings, source).run(stop)
    assert source_calls == 1


@pytest.mark.anyio
async def test_worker_rejects_source_capacity_violation() -> None:
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05, 1, 1)

    async def cancelled() -> bool:
        return False

    async def execute(_: worker.CancellationProbe, __: object) -> None:
        return None

    async def source(_: int) -> tuple[worker.WorkItem, ...]:
        item = worker.WorkItem(cancelled, execute)
        return (item, item)

    with pytest.raises(RuntimeError, match="exceeded requested capacity"):
        await worker.WorkerService(settings, source).run(asyncio.Event())


@pytest.mark.anyio
async def test_worker_cancels_overdue_work_after_grace_period() -> None:
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05, 1, 0.1)
    stop = asyncio.Event()
    was_cancelled = asyncio.Event()

    async def cancelled() -> bool:
        return False

    async def execute(_: worker.CancellationProbe, __: object) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            was_cancelled.set()

    async def source(_: int) -> tuple[worker.WorkItem, ...]:
        stop.set()
        return (worker.WorkItem(cancelled, execute),)

    await worker.WorkerService(settings, source).run(stop)
    assert was_cancelled.is_set()


@pytest.mark.anyio
async def test_work_handler_can_recheck_cancellation_at_safe_boundary() -> None:
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05, 1, 1)
    stop = asyncio.Event()
    checks = 0
    observed: list[bool] = []

    async def cancellation_requested() -> bool:
        nonlocal checks
        checks += 1
        return checks > 1

    async def execute(probe: worker.CancellationProbe, _: object) -> None:
        observed.append(await probe())
        stop.set()

    async def source(_: int) -> tuple[worker.WorkItem, ...]:
        return (worker.WorkItem(cancellation_requested, execute),)

    await worker.WorkerService(settings, source).run(stop)
    assert observed == [True]


@pytest.mark.anyio
async def test_process_signals_request_cooperative_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = config.WorkerSettings(DATABASE_URL, "worker-1", 0.05)
    handlers: dict[object, object] = {}
    restored: list[tuple[object, object]] = []

    monkeypatch.setattr(
        "agentops_incident_commander.apps.worker.signal.getsignal",
        lambda item: f"previous-{item}",
    )

    def install(item: object, handler: object) -> None:
        if callable(handler):
            handlers[item] = handler
        else:
            restored.append((item, handler))

    async def fake_serve(
        _: config.WorkerSettings,
        stop: asyncio.Event,
        **__: object,
    ) -> None:
        handler = handlers[signal.SIGTERM]
        assert callable(handler)
        handler(signal.SIGTERM, None)
        await asyncio.sleep(0)
        assert stop.is_set()

    monkeypatch.setattr("agentops_incident_commander.apps.worker.signal.signal", install)
    monkeypatch.setattr(worker, "serve", fake_serve)
    await worker._run_process(settings)

    assert len(restored) == 2


def test_worker_main_owns_async_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[Coroutine[Any, Any, None]] = []
    monkeypatch.setattr(
        "agentops_incident_commander.apps.worker.os.environ",
        {"AGENTOPS_DATABASE_URL": DATABASE_URL, "AGENTOPS_WORKER_ID": "worker-1"},
    )

    def run(coroutine: Coroutine[Any, Any, None]) -> None:
        received.append(coroutine)
        coroutine.close()

    monkeypatch.setattr("agentops_incident_commander.apps.worker.asyncio.run", run)
    assert worker.main() == 0
    assert len(received) == 1
    with pytest.raises(SystemExit, match="accepts no arguments"):
        worker.main(("unexpected",))


@pytest.mark.parametrize("failure", [None, "startup", "serve", "stop-during-startup"])
def test_worker_main_manages_deployment_runtime(
    monkeypatch: pytest.MonkeyPatch, failure: str | None
) -> None:
    lifecycle: list[str] = []
    handlers: dict[int, object] = {}
    monkeypatch.setattr(
        "agentops_incident_commander.apps.worker.os.environ",
        {"AGENTOPS_DATABASE_URL": DATABASE_URL, "AGENTOPS_WORKER_ID": "worker-1"},
    )
    monkeypatch.setattr(
        "agentops_incident_commander.apps.worker.signal.getsignal", lambda _: signal.SIG_DFL
    )
    monkeypatch.setattr(
        "agentops_incident_commander.apps.worker.signal.signal", handlers.__setitem__
    )

    class Runtime:
        async def run(
            self,
            request: InvestigationRunRequest,
            *,
            cancellation_requested: CancellationProbe,
            observer: ControlPlaneObserver,
        ) -> None:
            raise AssertionError("process test does not dispatch jobs")

    runtime = Runtime()

    @asynccontextmanager
    async def factory(settings: config.WorkerSettings) -> AsyncIterator[Runtime]:
        assert settings.worker_id == "worker-1"
        assert callable(handlers[signal.SIGTERM])
        lifecycle.append("open")
        try:
            if failure == "startup":
                raise RuntimeError("startup failed")
            if failure == "stop-during-startup":
                terminate = handlers[signal.SIGTERM]
                assert callable(terminate)
                terminate(signal.SIGTERM, None)
                await asyncio.sleep(0)
            yield runtime
        finally:
            lifecycle.append("close")

    async def fake_serve(
        _: config.WorkerSettings,
        stop: asyncio.Event,
        *,
        investigation_runtime: object,
        **__: object,
    ) -> None:
        lifecycle.append("serve")
        assert investigation_runtime is runtime
        if failure == "serve":
            raise RuntimeError("serve failed")
        terminate = handlers[signal.SIGTERM]
        assert callable(terminate)
        terminate(signal.SIGTERM, None)
        await asyncio.wait_for(stop.wait(), timeout=1)
        lifecycle.append("drained")

    monkeypatch.setattr(worker, "serve", fake_serve)
    if failure is None:
        assert worker.main(investigation_runtime_factory=factory) == 0
        assert lifecycle == ["open", "serve", "drained", "close"]
    elif failure == "stop-during-startup":
        assert worker.main(investigation_runtime_factory=factory) == 0
        assert lifecycle == ["open", "close"]
    else:
        with pytest.raises(RuntimeError, match=f"{failure} failed"):
            worker.main(investigation_runtime_factory=factory)
        assert lifecycle == (
            ["open", "serve", "close"] if failure == "serve" else ["open", "close"]
        )
    assert handlers == {signal.SIGINT: signal.SIG_DFL, signal.SIGTERM: signal.SIG_DFL}


def test_worker_main_handles_keyboard_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agentops_incident_commander.apps.worker.os.environ",
        {"AGENTOPS_DATABASE_URL": DATABASE_URL, "AGENTOPS_WORKER_ID": "worker-1"},
    )

    def interrupt(coroutine: Coroutine[Any, Any, None]) -> None:
        coroutine.close()
        raise KeyboardInterrupt

    monkeypatch.setattr("agentops_incident_commander.apps.worker.asyncio.run", interrupt)
    assert worker.main() == 0
