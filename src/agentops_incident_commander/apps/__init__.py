"""Independent API and worker process composition roots."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .correlation import IncidentCorrelationRuntime, compose_incident_correlation_runtime
    from .recovery import RollbackRecoveryRuntime, compose_rollback_recovery_runtime

__all__ = [
    "IncidentCorrelationRuntime",
    "RollbackRecoveryRuntime",
    "compose_incident_correlation_runtime",
    "compose_rollback_recovery_runtime",
]


def __getattr__(name: str) -> Any:
    """Preserve public composition exports without loading them for every process entry point."""
    if name in {"IncidentCorrelationRuntime", "compose_incident_correlation_runtime"}:
        from .correlation import IncidentCorrelationRuntime, compose_incident_correlation_runtime

        return {
            "IncidentCorrelationRuntime": IncidentCorrelationRuntime,
            "compose_incident_correlation_runtime": compose_incident_correlation_runtime,
        }[name]
    if name in {"RollbackRecoveryRuntime", "compose_rollback_recovery_runtime"}:
        from .recovery import RollbackRecoveryRuntime, compose_rollback_recovery_runtime

        return {
            "RollbackRecoveryRuntime": RollbackRecoveryRuntime,
            "compose_rollback_recovery_runtime": compose_rollback_recovery_runtime,
        }[name]
    raise AttributeError(name)
