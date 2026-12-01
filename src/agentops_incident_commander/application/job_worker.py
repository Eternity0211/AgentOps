"""Typed registration boundary for deterministic durable-job handlers."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from agentops_incident_commander.domain import JobLease

from .control_plane_observability import ControlPlaneObserver

CancellationProbe = Callable[[], Awaitable[bool]]
LeasedJobHandler = Callable[
    [JobLease, CancellationProbe, ControlPlaneObserver], Awaitable[None]
]

_TYPE_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:\.[a-z][a-z0-9_]*){1,7}$")
_VERSION_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}/v[1-9][0-9]*$")


@dataclass(frozen=True, slots=True)
class RegisteredJobHandler:
    """One exact job type/schema binding owned by trusted server composition."""

    job_type: str
    schema_version: str
    handle: LeasedJobHandler

    def __post_init__(self) -> None:
        if _TYPE_PATTERN.fullmatch(self.job_type) is None:
            raise ValueError("registered job type must be a dotted lowercase name")
        if _VERSION_PATTERN.fullmatch(self.schema_version) is None:
            raise ValueError("registered job schema version must use name/vN format")
        if not callable(self.handle):
            raise TypeError("registered job handler must be callable")


class JobHandlerRegistry:
    """Immutable exact-match handler allowlist; jobs never select imports or commands."""

    def __init__(self, handlers: Sequence[RegisteredJobHandler] = ()) -> None:
        indexed: dict[tuple[str, str], LeasedJobHandler] = {}
        for registration in handlers:
            key = (registration.job_type, registration.schema_version)
            if key in indexed:
                raise ValueError("duplicate registered job handler")
            indexed[key] = registration.handle
        self._handlers: Mapping[tuple[str, str], LeasedJobHandler] = MappingProxyType(indexed)

    @property
    def schemas(self) -> tuple[tuple[str, str], ...]:
        """Return the stable exact allowlist used to constrain PostgreSQL claims."""
        return tuple(sorted(self._handlers))

    def resolve(self, lease: JobLease) -> LeasedJobHandler:
        """Resolve only the already-claimed exact type/schema pair."""
        try:
            return self._handlers[(lease.job.type, lease.job.schema_version)]
        except KeyError as exc:
            raise LookupError("job schema is not registered") from exc
