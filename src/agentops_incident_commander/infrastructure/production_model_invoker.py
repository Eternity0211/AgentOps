"""Approved Diagnosis JSON requests with durable reservation and terminal audit."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentops_incident_commander.application import (
    ControlPlaneObserver,
    ModelCallTraceManager,
    ToolGateway,
)
from agentops_incident_commander.application.diagnosis_prompts import (
    ApprovedDiagnosisPromptResolver,
)
from agentops_incident_commander.domain import (
    MAX_MODEL_COST_NANOUNITS,
    MAX_MODEL_TOKENS,
    ActorId,
    ArtifactStorage,
    CausationId,
    CorrelationId,
    EvidenceId,
    IncidentId,
    InvalidDomainValueError,
    ModelCallId,
    ModelCallStatus,
    ModelCallTrace,
    ModelCost,
    ModelCostSource,
    ModelMetering,
    ModelMeteringUnavailableReason,
    ModelTokenUsage,
    Principal,
    PromptInjectionStatus,
    Role,
    SemanticVersion,
    Sha256Digest,
    TenantId,
    TrustClassification,
    WorkflowRunId,
)
from agentops_incident_commander.domain.model_calls import ModelCallReservation, WorkflowModelBudget
from agentops_incident_commander.workflows import (
    DiagnosisGraphState,
    DiagnosisReport,
    GraphPhase,
    diagnosis_report_fingerprint,
    node_operation_id,
)

from .persistence.runtime_ports import (
    PostgresWorkflowEvidenceStore,
    PostgresWorkflowModelTraceStore,
    PostgresWorkflowPromptStore,
)
from .production_context import summarize_evidence_artifact
from .production_model import (
    MODEL_NAME,
    DeepSeekDiagnosisTransport,
    ModelFailureCode,
    ProductionModelFailure,
)
from .production_planning_context import ProductionInvestigationScope, ProductionPlanningContext

_MILLION = 1_000_000
_INPUT_SCHEMA = SemanticVersion("1.2.0")
_ACTOR = ActorId("agentops-diagnosis-worker")


@dataclass(frozen=True, slots=True)
class DeepSeekRateCard:
    """Deployment-approved USD nanounits per million provider tokens."""

    version: SemanticVersion
    uncached_input: int
    cached_input: int
    output: int

    def __post_init__(self) -> None:
        limit = MAX_MODEL_COST_NANOUNITS // MAX_MODEL_TOKENS
        if not isinstance(self.version, SemanticVersion) or any(
            type(rate) is not int or not 0 <= rate <= limit
            for rate in (self.uncached_input, self.cached_input, self.output)
        ):
            raise InvalidDomainValueError("provider rate card must use bounded USD prices")

    @property
    def fingerprint(self) -> Sha256Digest:
        value = (
            f"deepseek:{MODEL_NAME}:USD:{self.version.value}:"
            f"{self.uncached_input}:{self.cached_input}:{self.output}"
        )
        return Sha256Digest(sha256(value.encode()).hexdigest())

    def reserve(self, input_tokens: int, output_tokens: int) -> ModelCallReservation:
        worst_input = max(self.uncached_input, self.cached_input)
        cost = (input_tokens * worst_input + output_tokens * self.output + _MILLION - 1) // _MILLION
        return ModelCallReservation(input_tokens, cost)

    def meter(self, usage: ModelTokenUsage | None) -> ModelMetering:
        if usage is None:
            return ModelMetering(None, None, ModelMeteringUnavailableReason.PROVIDER_DID_NOT_RETURN)
        uncached = usage.input_tokens - usage.cached_input_tokens
        scaled = uncached * self.uncached_input + usage.cached_input_tokens * self.cached_input
        scaled += usage.output_tokens * self.output
        cost = ModelCost(
            (scaled + _MILLION - 1) // _MILLION,
            "USD",
            ModelCostSource.RATE_CARD_CALCULATED,
            self.version,
        )
        return ModelMetering(usage, cost)


@dataclass(frozen=True, slots=True)
class AuditedProposal[T: BaseModel]:
    proposal: T
    trace: ModelCallTrace


class ProductionDiagnosisModelInvoker:
    """No provider dispatch before exact Prompt approval and a committed budget reservation."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        transport: DeepSeekDiagnosisTransport,
        rates: DeepSeekRateCard,
        observer: ControlPlaneObserver,
        *,
        artifact_storage: ArtifactStorage,
        gateway: ToolGateway,
        investigation_scope: ProductionInvestigationScope,
    ) -> None:
        self._sessions = sessions
        self._prompts = ApprovedDiagnosisPromptResolver(PostgresWorkflowPromptStore(sessions))
        self._evidence = PostgresWorkflowEvidenceStore(sessions)
        self._transport = transport
        self._rates = rates
        self._observer = observer
        self._artifacts = artifact_storage
        self._planning_context = ProductionPlanningContext(sessions, gateway, investigation_scope)

    @property
    def planning_context(self) -> ProductionPlanningContext:
        return self._planning_context

    async def invoke[T: BaseModel](
        self,
        state: DiagnosisGraphState,
        *,
        node: Literal["plan", "hypothesis"],
        operation_id: str,
        output_schema: type[T],
        output_version: SemanticVersion,
        validate_proposal: Callable[[T], None] | None = None,
        persist_proposal: Callable[[AsyncSession, T, ModelCallTrace], Awaitable[None]]
        | None = None,
    ) -> AuditedProposal[T]:
        phase = {"plan": GraphPhase.PLANNING, "hypothesis": GraphPhase.HYPOTHESIS}
        if (
            node not in phase
            or state.phase is not phase[node]
            or operation_id != node_operation_id(state, node)
        ):
            raise InvalidDomainValueError(
                "Diagnosis model operation is not authorized for this state"
            )
        prompt = await self._prompts.resolve_approved(
            state, node_name=node, operation_id=operation_id
        )
        params = prompt.model_parameters
        schemas = prompt.schema_compatibility
        if (
            (
                params.provider,
                params.model,
                params.temperature_basis_points,
                params.top_p_basis_points,
                params.seed,
            )
            != ("deepseek", MODEL_NAME, 0, 10_000, None)
            or (schemas.input_version, schemas.output_version) != (_INPUT_SCHEMA, output_version)
            or schemas.memory_context_version is not None
        ):
            raise InvalidDomainValueError(
                "Diagnosis Prompt does not match the production transport"
            )

        async with asyncio.timeout(10):
            context = await self._context(state, node)
        request = self._transport.prepare(
            prompt.content, context, max_output_tokens=params.max_output_tokens
        )
        # Use a conservative byte-based input estimate plus framing. Provider usage is checked
        # after dispatch because this layer does not own the provider's tokenizer.
        reservation = self._rates.reserve(len(request.body) + 256, request.max_output_tokens)

        async def persist_success(session: AsyncSession, trace: ModelCallTrace) -> None:
            assert persist_proposal is not None
            await persist_proposal(session, completion.proposal, trace)

        store = PostgresWorkflowModelTraceStore(
            self._sessions,
            max_calls_per_workflow=state.budgets.max_model_calls,
            budget=WorkflowModelBudget(
                state.budgets.max_tokens, state.budgets.max_cost_nanounits, self._rates.fingerprint
            ),
            reservation=reservation,
            success_effect=persist_success if persist_proposal is not None else None,
        )
        traces = ModelCallTraceManager(
            store,
            clock=lambda: datetime.now(UTC),
            id_factory=lambda: f"model-audit-{uuid4().hex}",
            observer=self._observer,
        )
        started = await traces.start(
            tenant_id=TenantId(state.tenant_id),
            incident_id=IncidentId(state.incident_id),
            workflow_run_id=WorkflowRunId(state.workflow_run_id),
            node=f"diagnosis.{node}",
            attempt=1,
            prompt=prompt,
            request_hash=request.fingerprint,
            actor_id=_ACTOR,
            correlation_id=CorrelationId(state.correlation_id),
            causation_id=CausationId(state.causation_id),
            call_id=ModelCallId(f"model-{operation_id}"),
        )
        try:
            completion = await self._transport.send(request, output_schema)
            metering = self._rates.meter(completion.usage)
            assert metering.cost is not None
            if (
                completion.usage.input_tokens > reservation.max_input_tokens
                or metering.cost.amount_nanounits > reservation.max_cost_nanounits
            ):
                raise ProductionModelFailure(ModelFailureCode.BUDGET_OVERRUN, completion.usage)
            if validate_proposal is not None:
                try:
                    validate_proposal(completion.proposal)
                except InvalidDomainValueError:
                    raise ProductionModelFailure(
                        ModelFailureCode.INVALID_OUTPUT, completion.usage
                    ) from None
        except ProductionModelFailure as failure:
            status = {
                ModelFailureCode.TIMEOUT: ModelCallStatus.TIMED_OUT,
                ModelFailureCode.MODEL_REFUSED: ModelCallStatus.REFUSED,
            }.get(failure.code, ModelCallStatus.FAILED)
            await traces.finish(
                started,
                status=status,
                metering=self._rates.meter(failure.usage),
                actor_id=_ACTOR,
                failure_code=failure.code.value,
            )
            raise
        except (Exception, asyncio.CancelledError) as error:
            cancelled = isinstance(error, asyncio.CancelledError)
            await traces.finish(
                started,
                status=ModelCallStatus.FAILED,
                actor_id=_ACTOR,
                metering=ModelMetering(
                    None, None, ModelMeteringUnavailableReason.CALL_FAILED_BEFORE_METERING
                ),
                failure_code="CANCELLED" if cancelled else ModelFailureCode.INVOCATION_FAILED.value,
            )
            if cancelled:
                raise
            raise ProductionModelFailure(ModelFailureCode.INVOCATION_FAILED) from None

        # The success hash covers the strict typed proposal, never a persisted provider body.
        response_hash = (
            diagnosis_report_fingerprint(completion.proposal)
            if isinstance(completion.proposal, DiagnosisReport)
            else Sha256Digest(sha256(completion.proposal.model_dump_json().encode()).hexdigest())
        )
        finished = await traces.finish(
            started,
            status=ModelCallStatus.SUCCEEDED,
            metering=metering,
            actor_id=_ACTOR,
            response_hash=response_hash,
        )
        return AuditedProposal(completion.proposal, finished)

    async def _context(self, state: DiagnosisGraphState, node: str) -> str:
        if len(state.evidence_ids) > 32:
            raise InvalidDomainValueError("Diagnosis context exceeds the evidence limit")
        tenant = TenantId(state.tenant_id)
        incident = IncidentId(state.incident_id)
        scope = await self._planning_context.project(state, planning=node == "plan")
        reader = Principal(_ACTOR, tenant, frozenset({Role.VIEWER}))
        observations = []
        now = datetime.now(UTC)
        for evidence_id in state.evidence_ids:
            evidence = await self._evidence.get(
                EvidenceId(evidence_id), tenant_id=tenant, incident_id=incident
            )
            if evidence is None or evidence.is_expired(at=now):
                raise InvalidDomainValueError(
                    "Diagnosis evidence is unavailable in the current scope"
                )
            if (
                evidence.prompt_injection_status is not PromptInjectionStatus.NONE
                or evidence.trust
                not in (
                    TrustClassification.DIRECT_OBSERVATION,
                    TrustClassification.DERIVED_OBSERVATION,
                )
            ):
                raise InvalidDomainValueError(
                    "Diagnosis evidence is ineligible for production context"
                )
            content = await asyncio.to_thread(
                self._artifacts.retrieve,
                evidence.artifact_id,
                incident_id=incident,
                principal=reader,
                at=now,
            )
            observations.append(
                {
                    "id": evidence.id.value,
                    "source": evidence.source_type.value,
                    "observed_from": evidence.observed_from.isoformat(),
                    "observed_to": evidence.observed_to.isoformat(),
                    "summary": summarize_evidence_artifact(evidence, content, now=now),
                }
            )
        return json.dumps(
            {
                "version": _INPUT_SCHEMA.value,
                "incident_id": incident.value,
                "node": node,
                **scope,
                "observations": observations,
            },
            separators=(",", ":"),
        )
