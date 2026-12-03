"""Compile and persist the production Planning node's read-only decisions."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application import ToolGateway
from agentops_incident_commander.application.diagnosis_prompts import (
    ApprovedDiagnosisPromptResolver,
)
from agentops_incident_commander.application.planning import (
    CompiledToolCall,
    PlanningBudgets,
    PlanningUsage,
    ProposedToolCall,
    compile_investigation_plan,
)
from agentops_incident_commander.domain import (
    InvalidDomainValueError,
    ModelCallId,
    ModelCallStatus,
    ModelCallTrace,
    SemanticVersion,
    Sha256Digest,
    TenantId,
    ToolRegistry,
    as_utc,
)
from agentops_incident_commander.workflows import (
    DiagnosisGraphState,
    GraphPhase,
    InvestigationPlan,
    PlanNodeResult,
    PlanToolCallReference,
    node_operation_id,
)
from agentops_incident_commander.workflows.diagnosis import MAX_INVESTIGATION_STEPS

from .persistence.diagnosis_plan_effects import PostgresDiagnosisPlanStore, StoredDiagnosisPlan
from .persistence.runtime_ports import PostgresWorkflowPromptStore
from .production_model_invoker import ProductionDiagnosisModelInvoker

_OUTPUT_VERSION = SemanticVersion("1.0.0")


class ProposedDiagnosisRead(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    step_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]
    tool_name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    tool_version: Annotated[
        str, Field(pattern=r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
    ]
    arguments: dict[str, JsonValue]


class DiagnosisPlanningProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    plan: InvestigationPlan
    tool_calls: tuple[ProposedDiagnosisRead, ...] = Field(
        min_length=1, max_length=MAX_INVESTIGATION_STEPS
    )


@dataclass(frozen=True, slots=True)
class CommittedDiagnosisReads:
    plan: PlanNodeResult
    calls: tuple[CompiledToolCall, ...]
    fingerprint: Sha256Digest


class ProductionDiagnosisPlanner:
    """Commit one Planning effect and replay it without starting a second model call."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        invoker: ProductionDiagnosisModelInvoker,
        *,
        max_parallelism: int = 4,
        max_wall_time_ms: int = 160_000,
    ) -> None:
        self._invoker = invoker
        self._context = invoker.planning_context
        self._store = PostgresDiagnosisPlanStore(sessions)
        self._prompts = ApprovedDiagnosisPromptResolver(PostgresWorkflowPromptStore(sessions))
        self._limits = PlanningBudgets(1, max_parallelism, max_wall_time_ms, 1, 1)

    @property
    def gateway(self) -> ToolGateway:
        return self._context.gateway

    async def plan(self, state: DiagnosisGraphState, *, operation_id: str) -> PlanNodeResult:
        if state.phase is not GraphPhase.PLANNING or operation_id != node_operation_id(
            state, "plan"
        ):
            raise InvalidDomainValueError("Diagnosis planning operation does not match graph state")
        call_id = ModelCallId(f"model-{operation_id}")
        stored = await self._store.load(TenantId(state.tenant_id), call_id)
        if stored is not None:
            await self._prompts.require_approved(state, node_name="plan", operation_id=operation_id)
            proposal_json, trace = stored.proposal_json, stored.trace
            proposal = _stored_proposal(proposal_json)
        else:
            result = await self._invoker.invoke(
                state,
                node="plan",
                operation_id=operation_id,
                output_schema=DiagnosisPlanningProposal,
                output_version=_OUTPUT_VERSION,
            )
            proposal, trace = result.proposal, result.trace
            proposal_json = proposal.model_dump_json()
        usage = _require_trace(trace, state, call_id, proposal_json)
        compiled = await self._compile(state, call_id, proposal, usage)
        if stored is None:
            await self._store.commit(
                StoredDiagnosisPlan(trace, proposal_json, compiled.fingerprint)
            )
        elif stored.fingerprint != compiled.fingerprint:
            raise InvalidDomainValueError("stored Diagnosis plan changed during recompilation")
        return compiled.plan

    async def restore_reads(
        self, state: DiagnosisGraphState, *, completed: bool = False
    ) -> CommittedDiagnosisReads:
        """Verify the Planning effect against the checkpoint that authorized its reads."""
        if state.phase is not GraphPhase.INVESTIGATING or not state.model_call_ids:
            raise InvalidDomainValueError("Diagnosis reads require a committed Planning checkpoint")
        node = "persist_evidence" if completed else "execute_read_tools"
        await self._prompts.require_approved(
            state, node_name=node, operation_id=node_operation_id(state, node)
        )
        call_id = ModelCallId(state.model_call_ids[-1])
        effect = await self._store.load(TenantId(state.tenant_id), call_id)
        if effect is None:
            raise InvalidDomainValueError("Diagnosis reads have no committed plan")
        proposal = _stored_proposal(effect.proposal_json)
        usage = _require_trace(effect.trace, state, call_id, effect.proposal_json)
        previous = _planning_checkpoint(state, len(proposal.tool_calls), usage, completed=completed)
        if call_id.value != f"model-{node_operation_id(previous, 'plan')}":
            raise InvalidDomainValueError("Diagnosis reads do not match the Planning operation")
        compiled = await self._compile(previous, call_id, proposal, usage)
        if (
            effect.fingerprint != compiled.fingerprint
            or previous.tool_call_ids + compiled.plan.tool_call_ids != state.tool_call_ids
            or previous.tool_query_fingerprints + compiled.plan.query_fingerprints
            != state.tool_query_fingerprints
        ):
            raise InvalidDomainValueError(
                "Diagnosis read references do not match the committed plan"
            )
        return compiled

    async def _compile(
        self,
        state: DiagnosisGraphState,
        call_id: ModelCallId,
        proposal: DiagnosisPlanningProposal,
        usage: PlanningUsage,
    ) -> CommittedDiagnosisReads:
        incident = await self._context.load_incident(state)
        window = self._context.window(incident)
        scope = self._context.scope
        registry = ToolRegistry(self._context.catalog())
        steps = {step.step_id: step for step in proposal.plan.steps}
        if any(
            steps[dependency].parallel_group >= step.parallel_group
            for step in proposal.plan.steps
            for dependency in step.depends_on
        ):
            raise InvalidDomainValueError(
                "Diagnosis plan dependencies must precede their read wave"
            )
        calls = []
        for read in proposal.tool_calls:
            version = SemanticVersion(read.tool_version)
            tool = registry.resolve(read.tool_name, version)
            step = steps.get(read.step_id)
            if step is None or self._context.source(tool) is not step.expected_source:
                raise InvalidDomainValueError("Diagnosis plan tool does not match the step source")
            args: dict[str, object] = dict(read.arguments)
            service = args.get("root_service" if tool.name == "get_service_topology" else "service")
            if (
                not isinstance(service, str)
                or service not in scope.services
                or args.get("environment") != scope.environment
            ):
                raise InvalidDomainValueError("Diagnosis plan tool is outside the service scope")
            if tool.name != "get_service_topology":
                args["start"], args["end"] = _canonical_window(args, window)
            calls.append(ProposedToolCall.from_mapping(read.step_id, read.tool_name, version, args))

        budgets = state.budgets
        cost_remaining = budgets.max_cost_nanounits - budgets.used_cost_nanounits
        if usage.cost_nanounits > cost_remaining:
            raise InvalidDomainValueError("Diagnosis plan exceeds the remaining cost budget")
        compiled = compile_investigation_plan(
            proposal.plan,
            tuple(calls),
            registry=registry,
            budgets=PlanningBudgets(
                max_steps=self._context.remaining_steps(state),
                max_parallelism=self._limits.max_parallelism,
                max_wall_time_ms=self._limits.max_wall_time_ms,
                max_model_tokens=budgets.max_tokens - budgets.used_tokens,
                max_cost_nanounits=max(1, cost_remaining),
            ),
            usage=usage,
            prior_query_fingerprints=frozenset(state.tool_query_fingerprints),
        )
        references = tuple(
            PlanToolCallReference(
                call_id=f"tool-{_hash(f'{call_id.value}:{call.step_id}').value}",
                step_id=call.step_id,
                tool_name=call.tool_name,
                tool_version=call.tool_version.value,
            )
            for call in compiled.calls
        )
        fingerprints = tuple(call.query_fingerprint for call in compiled.calls)
        fingerprint = _hash(
            json.dumps(
                {
                    "model_call": call_id.value,
                    "incident": incident.id.value,
                    "service": incident.service,
                    "environment": scope.environment,
                    "services": sorted(scope.services),
                    "window": [bound.isoformat() for bound in window],
                    "calls": [
                        [ref.call_id, call.query_fingerprint, call.worst_case_duration_ms]
                        for ref, call in zip(references, compiled.calls, strict=True)
                    ],
                    "model_tokens": usage.model_tokens,
                    "cost_nanounits": usage.cost_nanounits,
                },
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        return CommittedDiagnosisReads(
            plan=PlanNodeResult(
                call_id.value,
                compiled.plan,
                references,
                fingerprints,
                len(references),
                compiled.model_tokens,
                compiled.cost_nanounits,
            ),
            calls=compiled.calls,
            fingerprint=fingerprint,
        )


def _stored_proposal(payload: str) -> DiagnosisPlanningProposal:
    try:
        return DiagnosisPlanningProposal.model_validate_json(payload)
    except ValidationError:
        raise InvalidDomainValueError("stored Diagnosis plan is malformed") from None


def _planning_checkpoint(
    state: DiagnosisGraphState, count: int, usage: PlanningUsage, *, completed: bool
) -> DiagnosisGraphState:
    prior_count = len(state.tool_call_ids) - count
    expected_reads = len(state.tool_call_ids) if completed else prior_count
    if (
        prior_count < 0
        or state.budgets.used_tool_calls != expected_reads
        or len(state.tool_query_fingerprints) != len(state.tool_call_ids)
    ):
        raise InvalidDomainValueError("Diagnosis read checkpoint counters do not match the plan")
    payload = state.model_dump()
    payload.update(
        phase=GraphPhase.PLANNING,
        checkpoint_sequence=state.checkpoint_sequence - (2 if completed else 1),
        model_call_ids=state.model_call_ids[:-1],
        tool_call_ids=state.tool_call_ids[:prior_count],
        tool_query_fingerprints=state.tool_query_fingerprints[:prior_count],
        budgets={
            **state.budgets.model_dump(),
            "used_steps": state.budgets.used_steps - count,
            "used_model_calls": state.budgets.used_model_calls - 1,
            "used_tool_calls": prior_count,
            "used_tokens": state.budgets.used_tokens - usage.model_tokens,
            "used_cost_nanounits": state.budgets.used_cost_nanounits - usage.cost_nanounits,
        },
    )
    try:
        return DiagnosisGraphState.model_validate(payload)
    except ValidationError:
        raise InvalidDomainValueError(
            "Diagnosis read checkpoint has invalid prior counters"
        ) from None


def _canonical_window(
    args: dict[str, object], window: tuple[datetime, datetime]
) -> tuple[str, str]:
    try:
        start, end = args.get("start"), args.get("end")
        if not isinstance(start, str) or not isinstance(end, str):
            raise ValueError
        lower = as_utc(datetime.fromisoformat(start))
        upper = as_utc(datetime.fromisoformat(end))
        if not window[0] <= lower < upper <= window[1]:
            raise ValueError
        return lower.isoformat(), upper.isoformat()
    except (ValueError, OverflowError):
        raise InvalidDomainValueError(
            "Diagnosis plan tool is outside the Incident window"
        ) from None


def _require_trace(
    trace: ModelCallTrace, state: DiagnosisGraphState, call_id: ModelCallId, proposal_json: str
) -> PlanningUsage:
    metering = trace.metering
    if (
        trace.id != call_id
        or trace.tenant_id.value != state.tenant_id
        or trace.incident_id.value != state.incident_id
        or trace.workflow_run_id.value != state.workflow_run_id
        or trace.correlation_id.value != state.correlation_id
        or trace.causation_id.value != state.causation_id
        or trace.prompt.prompt_id.value != state.prompt.prompt_id
        or trace.prompt.version.value != state.prompt.version
        or trace.prompt_fingerprint.value != state.prompt.content_fingerprint
        or trace.node != "diagnosis.plan"
        or trace.status is not ModelCallStatus.SUCCEEDED
        or trace.output_schema_version != _OUTPUT_VERSION
        or trace.response_hash != _hash(proposal_json)
        or metering is None
        or metering.token_usage is None
        or metering.cost is None
    ):
        raise InvalidDomainValueError("Diagnosis plan does not match a successful model trace")
    return PlanningUsage(metering.token_usage.total_tokens, metering.cost.amount_nanounits)


def _hash(document: str) -> Sha256Digest:
    return Sha256Digest(sha256(document.encode()).hexdigest())
