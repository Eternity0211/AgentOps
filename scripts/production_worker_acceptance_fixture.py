"""Acceptance-only process for a stale lease and real graph checkpoint recovery."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
from typing import Never

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from agentops_incident_commander.application.investigation_job import InvestigationRunRequest
from agentops_incident_commander.apps.config import WorkerSettings
from agentops_incident_commander.apps.worker import main
from agentops_incident_commander.domain import (
    ActorId,
    Artifact,
    ArtifactId,
    EvidenceSourceType,
    Principal,
    RedactionStatus,
    RetentionClass,
    Role,
    Sha256Digest,
)
from agentops_incident_commander.infrastructure.checkpoints import (
    checkpoint_connection_url,
    postgres_diagnosis_checkpointer,
)
from agentops_incident_commander.infrastructure.diagnosis_runtime import (
    CheckpointExecutionStatus,
    DiagnosisWorkflowRunner,
)
from agentops_incident_commander.infrastructure.investigation_runtime import (
    CheckpointedInvestigationRuntime,
)
from agentops_incident_commander.infrastructure.persistence import PostgresDiagnosisProgressRecorder
from agentops_incident_commander.infrastructure.postgres_artifacts import PostgresArtifactStorage
from agentops_incident_commander.workflows import (
    ContextLoadResult,
    DiagnosisGraphState,
    DiagnosisRuntimeContext,
    GraphBudgetState,
    GraphPhase,
    GraphPromptReference,
    InvestigationPlan,
    InvestigationStep,
    PlanNodeResult,
    PlanToolCallReference,
    build_diagnosis_graph,
)

CRASH_EXIT = 75


async def _stop_on_deadline() -> None:
    await asyncio.sleep(60)
    signal.raise_signal(signal.SIGTERM)


def _initial(request: InvestigationRunRequest) -> DiagnosisGraphState:
    return DiagnosisGraphState(
        state_schema_version="1.3.0",
        graph_version="1.0.0",
        tenant_id=request.tenant_id.value,
        incident_id=request.incident_id.value,
        workflow_run_id=request.workflow_run_id.value,
        correlation_id=request.correlation_id.value,
        causation_id=request.causation_id.value,
        phase=GraphPhase.CONTEXT_LOADING,
        budgets=GraphBudgetState(
            max_steps=2,
            used_steps=0,
            max_tool_calls=2,
            used_tool_calls=0,
            max_model_calls=1,
            used_model_calls=0,
            max_replans=0,
            used_replans=0,
            max_tokens=100,
            used_tokens=0,
            max_cost_nanounits=100,
            used_cost_nanounits=0,
        ),
        prompt=GraphPromptReference(
            prompt_id="acceptance", version="1.0.0", content_fingerprint="a" * 64
        ),
        checkpoint_sequence=0,
        updated_at=datetime.now(UTC),
    )


class FixturePorts:
    def __init__(self, *, crash: bool) -> None:
        self.crash = crash

    async def require_approved(self, state: DiagnosisGraphState, **_: object) -> None:
        if state.prompt.prompt_id != "acceptance":
            raise RuntimeError("unexpected acceptance prompt")

    async def load_context(self, state: DiagnosisGraphState, **_: object) -> ContextLoadResult:
        if not self.crash:
            raise RuntimeError("replacement worker unexpectedly replayed context loading")
        return ContextLoadResult()

    async def plan(self, state: DiagnosisGraphState, **_: object) -> PlanNodeResult:
        if state.checkpoint_sequence != 1:
            raise RuntimeError("acceptance worker did not reach the planning checkpoint")
        if self.crash:
            # Arrival at the next node means the prior node's graph checkpoint is durable.
            os._exit(CRASH_EXIT)
        steps = tuple(
            InvestigationStep(
                step_id=f"step-{index}",
                objective="Inspect the service error rate",
                expected_source=EvidenceSourceType.METRIC,
                parallel_group=0,
            )
            for index in (1, 2)
        )
        return PlanNodeResult(
            "acceptance-plan-model",
            InvestigationPlan(
                schema_version="1.0.0",
                plan_id="acceptance-plan",
                summary="Inspect metrics",
                steps=steps,
            ),
            tuple(
                PlanToolCallReference(
                    call_id=f"acceptance-{step.step_id}",
                    step_id=step.step_id,
                    tool_name="query_metrics",
                    tool_version="1.0.0",
                )
                for step in steps
            ),
            ("1" * 64, "1" * 64),
            2,
            10,
            1,
        )

    async def record_handoff(self, state: DiagnosisGraphState, **_: object) -> None:
        if state.error_code != "REPEATED_EQUIVALENT_QUERY":
            raise RuntimeError("unexpected acceptance graph route")
        signal.raise_signal(signal.SIGTERM)

    async def _unexpected(self, *_: object, **__: object) -> Never:
        raise RuntimeError("acceptance fixture attempted an external effect")

    load_tool_batches = _unexpected
    execute_read_tool = _unexpected
    persist_evidence = _unexpected
    hypothesize = _unexpected
    evaluate_evidence_gate = _unexpected


@asynccontextmanager
async def open_runtime(
    settings: WorkerSettings, storage: PostgresArtifactStorage
) -> AsyncIterator[CheckpointedInvestigationRuntime]:
    mode = os.environ.get("AGENTOPS_ACCEPTANCE_WORKER_MODE")
    if mode not in ("crash", "resume") or settings.recovery_mutation_enabled:
        raise RuntimeError("invalid acceptance worker mode")
    crash = mode == "crash"
    deadline = asyncio.create_task(_stop_on_deadline())
    engine = create_async_engine(settings.database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    initial: DiagnosisGraphState | None = None

    async def initial_state(request: InvestigationRunRequest) -> DiagnosisGraphState:
        nonlocal initial
        if request.job_id.value != "job-worker-acceptance" or request.attempt != (
            1 if crash else 2
        ):
            raise RuntimeError("unexpected acceptance job lease")
        artifact_id = ArtifactId("worker-acceptance-artifact")
        content = b'{"fixture":"worker-acceptance"}'
        now = datetime.now(UTC)
        principal = Principal(
            ActorId("worker-acceptance"), request.tenant_id, frozenset({Role.VIEWER})
        )
        if crash:
            artifact = Artifact(
                id=artifact_id,
                tenant_id=request.tenant_id,
                incident_id=request.incident_id,
                locator=storage.locator(artifact_id),
                media_type="application/json",
                content_schema_version="1.0.0",
                content_hash=Sha256Digest(sha256(content).hexdigest()),
                size_bytes=len(content),
                retention_class=RetentionClass.INCIDENT,
                created_at=now,
                expires_at=None,
                redaction_status=RedactionStatus.NOT_REQUIRED,
                encrypted=True,
            )
            await asyncio.to_thread(storage.store, artifact, content)
        else:
            recovered = await asyncio.to_thread(
                storage.retrieve,
                artifact_id,
                incident_id=request.incident_id,
                principal=principal,
                at=now,
            )
            if recovered.content != content or not recovered.artifact.encrypted:
                raise RuntimeError("acceptance Worker could not recover its encrypted Artifact")
        initial = _initial(request)
        return initial

    async def context(_: InvestigationRunRequest) -> DiagnosisRuntimeContext:
        ports = FixturePorts(crash=crash)
        return DiagnosisRuntimeContext(ports, ports, PostgresDiagnosisProgressRecorder(sessions))

    try:
        async with postgres_diagnosis_checkpointer(
            checkpoint_connection_url(settings.database_url), initialize_schema=False
        ) as saver:
            runner = DiagnosisWorkflowRunner(build_diagnosis_graph(checkpointer=saver))
            yield CheckpointedInvestigationRuntime(runner, initial_state, context)
            if not crash:
                if initial is None:
                    raise RuntimeError("acceptance worker did not claim its job")
                history = await runner.history(initial, limit=1)
                if (
                    not history
                    or history[0].phase is not GraphPhase.HUMAN_HANDOFF
                    or history[0].status is not CheckpointExecutionStatus.COMPLETE
                    or history[0].checkpoint_sequence != 3
                ):
                    raise RuntimeError("acceptance worker did not persist the handoff checkpoint")
    finally:
        deadline.cancel()
        await asyncio.gather(deadline, return_exceptions=True)
        await engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main(artifact_investigation_runtime_factory=open_runtime))
