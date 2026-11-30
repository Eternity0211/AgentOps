"""Test-only real FastAPI process for Next.js same-origin browser acceptance."""

from __future__ import annotations

from typing import Any, cast

import uvicorn

from agentops_incident_commander.apps.api import create_app
from agentops_incident_commander.apps.api_v1 import SessionFactory
from agentops_incident_commander.apps.config import ApiSettings
from agentops_incident_commander.domain import ActorId, Principal, Role, TenantId


class Observer:
    def record(self, _: object) -> None:
        return None

    async def shutdown(self) -> None:
        return None


async def principal(_: object) -> Principal:
    return Principal(
        ActorId("viewer-integration"),
        TenantId("tenant-integration"),
        frozenset({Role.VIEWER}),
    )


app = create_app(
    ApiSettings(
        "postgresql+asyncpg://unused:unused@127.0.0.1/unused",
        "127.0.0.1",
        18_000,
    ),
    session_factory=cast(SessionFactory, cast(Any, lambda: None)),
    principal_resolver=principal,
    control_plane_observer=cast(Any, Observer()),
)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=18_000, log_level="warning")
