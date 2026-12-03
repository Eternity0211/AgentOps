"""Trusted Incident scope and executable read catalog for production Diagnosis."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application import ToolGateway
from agentops_incident_commander.domain import (
    EvidenceSourceType,
    IncidentId,
    InvalidDomainValueError,
    Permission,
    TenantId,
    ToolRisk,
)
from agentops_incident_commander.workflows import DiagnosisGraphState
from agentops_incident_commander.workflows.diagnosis import MAX_INVESTIGATION_STEPS

from .persistence.repositories import IncidentRepository
from .tool_adapters import (
    get_service_topology_definition,
    query_deployments_definition,
    query_logs_definition,
    query_metrics_definition,
    query_traces_definition,
)

_SERVICE = re.compile(r"[a-z][a-z0-9-]{0,127}")
_TOOL_SOURCES = {
    query_metrics_definition().identity: EvidenceSourceType.METRIC,
    query_logs_definition().identity: EvidenceSourceType.LOG,
    query_traces_definition().identity: EvidenceSourceType.TRACE,
    query_deployments_definition().identity: EvidenceSourceType.DEPLOYMENT,
    get_service_topology_definition().identity: EvidenceSourceType.TOPOLOGY,
}


@dataclass(frozen=True, slots=True)
class ProductionInvestigationScope:
    """Startup-owned binding for a Worker serving one tenant and environment."""

    tenant_id: TenantId
    environment: Literal["production", "staging"]
    services: frozenset[str]
    lookback: timedelta = timedelta(minutes=15)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.tenant_id, TenantId)
            or self.environment not in ("production", "staging")
            or not isinstance(self.services, frozenset)
            or not 1 <= len(self.services) <= 256
            or any(
                not isinstance(service, str) or not _SERVICE.fullmatch(service)
                for service in self.services
            )
            or not isinstance(self.lookback, timedelta)
            or not timedelta(seconds=1) <= self.lookback <= timedelta(hours=1)
            or self.lookback.microseconds
        ):
            raise InvalidDomainValueError("production investigation scope is invalid")


class ProductionPlanningContext:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        gateway: ToolGateway,
        scope: ProductionInvestigationScope,
    ) -> None:
        self._sessions = sessions
        self._gateway = gateway
        self._scope = scope

    async def project(self, state: DiagnosisGraphState, *, planning: bool) -> dict[str, object]:
        if state.tenant_id != self._scope.tenant_id.value:
            raise InvalidDomainValueError("Diagnosis Incident is outside the deployment tenant")
        async with self._sessions() as session:
            incident = await IncidentRepository(session).get_for_tenant(
                IncidentId(state.incident_id), self._scope.tenant_id
            )
        if incident is None or incident.service not in self._scope.services:
            raise InvalidDomainValueError("Diagnosis Incident is outside the deployment scope")

        # A retry or replan uses the same window even if lifecycle events have advanced.
        end = incident.opened_at.replace(microsecond=0)
        start = end - self._scope.lookback
        context: dict[str, object] = {
            "incident_scope": {
                "service": incident.service,
                "severity": incident.severity.value,
                "environment": self._scope.environment,
                "allowed_services": sorted(self._scope.services),
                "start": start.isoformat(),
                "end": end.isoformat(),
            },
        }
        if planning:
            context["planning"] = self._plan_input(state)
        return context

    def _plan_input(self, state: DiagnosisGraphState) -> dict[str, object]:
        budgets = state.budgets
        remaining = min(
            MAX_INVESTIGATION_STEPS,
            budgets.max_steps - budgets.used_steps,
            budgets.max_tool_calls - budgets.used_tool_calls,
        )
        if remaining <= 0:
            raise InvalidDomainValueError("Diagnosis planning has no remaining tool steps")
        tools = [
            {
                "name": tool.name,
                "version": tool.semantic_version.value,
                "source": _TOOL_SOURCES[tool.identity].value,
                "input_schema": tool.input_schema.as_dict(),
            }
            for tool in self._gateway.diagnosis_catalog()
            if tool.identity in _TOOL_SOURCES
            and tool.risk is ToolRisk.LOW
            and tool.required_permission is Permission.EVIDENCE_READ
        ]
        if not tools:
            raise InvalidDomainValueError("Diagnosis planning has no enabled production read tools")
        return {
            "tools": tools,
            "max_steps": remaining,
            "replans_remaining": budgets.max_replans - budgets.used_replans,
        }
