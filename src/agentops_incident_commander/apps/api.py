"""FastAPI-only control-plane process composition."""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext
from typing import Any

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.middleware.base import RequestResponseEndpoint

from agentops_incident_commander.application.browser_auth import BrowserAuthSettings
from agentops_incident_commander.domain import ArtifactStorage, OpaqueIdentifier, utc_now
from agentops_incident_commander.infrastructure import (
    HttpJwksProvider,
    HttpOidcCodeClient,
    OidcTokenVerifier,
    OidcVerifierSettings,
    create_control_plane_observer,
)
from agentops_incident_commander.infrastructure.postgres_artifacts import (
    open_postgres_artifact_storage,
)

from .api_contracts import install_openapi_contract
from .api_errors import REQUEST_ID_HEADER, install_error_handlers
from .api_v1 import (
    Clock,
    IdFactory,
    PrincipalResolver,
    SessionFactory,
    build_api_v1_router,
    deny_unconfigured_authentication,
    new_identifier,
)
from .browser_auth import BrowserAuthRuntime, build_browser_auth_router
from .config import ApiSettings
from .database_runtime import DatabaseProbe, database_probe
from .observability import ProcessControlPlaneObserver, shutdown_process_observer


def create_app(
    settings: ApiSettings,
    *,
    session_factory: SessionFactory | None = None,
    principal_resolver: PrincipalResolver | None = None,
    clock: Clock | None = None,
    id_factory: IdFactory | None = None,
    request_id_factory: IdFactory | None = None,
    artifact_storage: ArtifactStorage | None = None,
    control_plane_observer: ProcessControlPlaneObserver | None = None,
    telemetry_environment: Mapping[str, str] | None = None,
    browser_auth_runtime: BrowserAuthRuntime | None = None,
    readiness_probe: DatabaseProbe | None = None,
) -> FastAPI:
    """Create the HTTP process without starting worker tasks in its lifespan."""
    engine = None
    if session_factory is None:
        engine = create_async_engine(settings.database_url, pool_pre_ping=True)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)
    observer = (
        control_plane_observer
        if control_plane_observer is not None
        else create_control_plane_observer(
            service_name="agentops-api",
            environment=telemetry_environment,
        )
    )
    if browser_auth_runtime is None and settings.oidc is not None:
        oidc = settings.oidc
        oidc_ssl_context = (
            ssl.create_default_context(cafile=oidc.ca_file) if oidc.ca_file is not None else None
        )
        browser_auth_runtime = BrowserAuthRuntime(
            BrowserAuthSettings(
                oidc.authorization_endpoint,
                oidc.client_id,
                oidc.redirect_uri,
                oidc.login_ttl_seconds,
                oidc.session_ttl_seconds,
            ),
            session_factory,
            HttpOidcCodeClient(
                oidc.token_endpoint,
                client_id=oidc.client_id,
                redirect_uri=oidc.redirect_uri,
                client_secret=oidc.client_secret,
                ssl_context=oidc_ssl_context,
            ),
            OidcTokenVerifier(
                OidcVerifierSettings(oidc.issuer, oidc.audience),
                HttpJwksProvider(oidc.jwks_url, ssl_context=oidc_ssl_context),
            ),
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> Any:
        try:
            yield
        finally:
            await shutdown_process_observer(observer, process_role="api")
            if engine is not None:
                await engine.dispose()

    app = FastAPI(title="AgentOps Incident Commander API", version="1.0.0", lifespan=lifespan)
    app.state.process_role = "api"
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.control_plane_observer = observer
    request_ids = request_id_factory or new_identifier
    ready = readiness_probe or database_probe(settings.database_url)

    @app.middleware("http")
    async def correlate_request(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.request_id = OpaqueIdentifier(request_ids()).value
        response = await call_next(request)
        response.headers[REQUEST_ID_HEADER] = request.state.request_id
        return response

    install_error_handlers(app)

    @app.get("/healthz", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "healthy", "role": "api"}

    @app.get("/readyz", include_in_schema=False)
    async def readiness() -> Response:
        if await ready():
            return JSONResponse({"status": "ready", "role": "api"})
        return JSONResponse(
            {"status": "unavailable", "role": "api"},
            status_code=503,
        )

    if browser_auth_runtime is not None:
        app.include_router(build_browser_auth_router(browser_auth_runtime))

    app.include_router(
        build_api_v1_router(
            session_factory,
            principal_resolver=(
                principal_resolver
                or (
                    browser_auth_runtime.principal
                    if browser_auth_runtime is not None
                    else deny_unconfigured_authentication
                )
            ),
            clock=clock or utc_now,
            id_factory=id_factory or new_identifier,
            artifact_storage=artifact_storage,
            observer=observer,
        )
    )
    install_openapi_contract(app)

    return app


def main(argv: Sequence[str] | None = None) -> int:
    """Load API-only settings and run the HTTP server."""
    if argv:
        raise SystemExit("agentops-api accepts no arguments")
    settings = ApiSettings.load(os.environ)
    artifacts = settings.artifacts
    storage_context = (
        nullcontext(None)
        if artifacts is None
        else open_postgres_artifact_storage(
            settings.database_url, keys=dict(artifacts.keys), write_key=artifacts.write_key
        )
    )
    with storage_context as storage:
        uvicorn.run(
            create_app(settings, artifact_storage=storage, telemetry_environment=os.environ),
            host=settings.host,
            port=settings.port,
        )
    return 0
