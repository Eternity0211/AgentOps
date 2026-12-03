"""Trusted Incident scope and executable read catalog for production Diagnosis."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application import ToolGateway
from agentops_incident_commander.domain import (
    EvidenceSourceType,
    Incident,
    IncidentId,
    InvalidDomainValueError,
    Permission,
    TenantId,
    ToolDefinition,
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
        incident = await self.load_incident(state)
        start, end = self.window(incident)
        context: dict[str, object] = {
            "incident_scope": {
                "service": incident.service,
                "severity": incident.severity.value,
                "environment": self.scope.environment,
                "allowed_services": sorted(self.scope.services),
                "start": start.isoformat(),
                "end": end.isoformat(),
            },
        }
        if planning:
            context["planning"] = self._plan_input(state)
        return context

    @property
    def scope(self) -> ProductionInvestigationScope:
        return self._scope

    @property
    def gateway(self) -> ToolGateway:
        return self._gateway

    async def load_incident(self, state: DiagnosisGraphState) -> Incident:
        if state.tenant_id != self._scope.tenant_id.value:
            raise InvalidDomainValueError("Diagnosis Incident is outside the deployment tenant")
        async with self._sessions() as session:
            incident = await IncidentRepository(session).get_for_tenant(
                IncidentId(state.incident_id), self._scope.tenant_id
            )
        if incident is None or incident.service not in self._scope.services:
            raise InvalidDomainValueError("Diagnosis Incident is outside the deployment scope")
        return incident

    def window(self, incident: Incident) -> tuple[datetime, datetime]:
        # A retry or replan uses the same window even if lifecycle events have advanced.
        end = incident.opened_at.replace(microsecond=0)
        return end - self._scope.lookback, end

    def catalog(self) -> tuple[ToolDefinition, ...]:
        tools = tuple(
            tool
            for tool in self._gateway.diagnosis_catalog()
            if tool.identity in _TOOL_SOURCES
            and tool.risk is ToolRisk.LOW
            and tool.required_permission is Permission.EVIDENCE_READ
        )
        if not tools:
            raise InvalidDomainValueError("Diagnosis planning has no enabled production read tools")
        return tools

    @staticmethod
    def source(tool: ToolDefinition) -> EvidenceSourceType:
        return _TOOL_SOURCES[tool.identity]

    @staticmethod
    def remaining_steps(state: DiagnosisGraphState) -> int:
        budgets = state.budgets
        remaining = min(
            MAX_INVESTIGATION_STEPS,
            budgets.max_steps - budgets.used_steps,
            budgets.max_tool_calls - budgets.used_tool_calls,
        )
        if remaining <= 0:
            raise InvalidDomainValueError("Diagnosis planning has no remaining tool steps")
        return remaining

    def _plan_input(self, state: DiagnosisGraphState) -> dict[str, object]:
        remaining = self.remaining_steps(state)
        return {
            "tools": [
                {
                    "name": tool.name,
                    "version": tool.semantic_version.value,
                    "source": self.source(tool).value,
                    "input_schema": tool.input_schema.as_dict(),
                }
                for tool in self.catalog()
            ],
            "max_steps": remaining,
            "replans_remaining": state.budgets.max_replans - state.budgets.used_replans,
        }
