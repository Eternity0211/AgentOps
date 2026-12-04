"""Register a synthetic approved Prompt in the disposable startup rehearsal."""

from __future__ import annotations

import asyncio
import os
from itertools import count

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from agentops_incident_commander.application.prompt_registry import PromptLifecycleManager
from agentops_incident_commander.apps.config import DatabaseSettings
from agentops_incident_commander.domain import (
    ActorId,
    CausationId,
    CorrelationId,
    Principal,
    PromptDefinition,
    PromptId,
    PromptModelParameters,
    PromptPurpose,
    PromptRegressionEvaluation,
    PromptRegressionFixtureResult,
    PromptSchemaCompatibility,
    PromptTraceLink,
    PromptVersionReference,
    Role,
    SemanticVersion,
    TenantId,
    utc_now,
)
from agentops_incident_commander.infrastructure.persistence.runtime_ports import (
    PostgresWorkflowPromptStore,
)
from agentops_incident_commander.workflows import DiagnosisReport


async def seed_diagnosis_prompt() -> None:
    if os.environ.get("AGENTOPS_WORKER_ID") != "acceptance-prompt-fixture":
        raise RuntimeError("invalid production acceptance scope")
    engine = create_async_engine(DatabaseSettings.load(os.environ).database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    actor = ActorId("acceptance-prompt-admin")
    tenant = TenantId("tenant-acceptance")
    principal = Principal(actor, tenant, frozenset({Role.ADMIN}))
    correlation = CorrelationId("acceptance-prompt-lifecycle")
    causes = (
        CausationId("draft-fixture"),
        CausationId("evaluate-fixture"),
        CausationId("promote-fixture"),
    )
    now = utc_now()
    prompt = PromptDefinition.create(
        prompt_id=PromptId("acceptance-diagnosis"),
        version=SemanticVersion("1.0.0"),
        purpose=PromptPurpose.DIAGNOSIS,
        content="Return only typed Diagnosis JSON. This is a disposable acceptance fixture.",
        model_parameters=PromptModelParameters("deepseek", "deepseek-flash", 0, 10_000, 32),
        schema_compatibility=PromptSchemaCompatibility(
            SemanticVersion("1.2.0"), SemanticVersion("1.0.0")
        ),
        trace=PromptTraceLink(actor, correlation, causes[0], now),
    )
    report = DiagnosisReport.model_validate_json(
        '{"schema_version":"1.0.0","incident_id":"acceptance-fixture","disposition":"REFUSED",'
        '"explanation":"Disposable schema fixture."}'
    )
    reference = PromptVersionReference(prompt.prompt_id, prompt.version)
    regression = PromptRegressionEvaluation(
        reference,
        SemanticVersion("1.0.0"),
        (PromptRegressionFixtureResult("typed-refusal", not report.candidates),),
        now,
    )
    ids = count(1)
    manager = PromptLifecycleManager(
        PostgresWorkflowPromptStore(sessions),
        clock=utc_now,
        id_factory=lambda: f"startup-fixture-prompt-{next(ids)}",
    )
    try:
        async with engine.connect() as connection:
            if await connection.scalar(text("SELECT current_user")) != "agentops_runtime":
                raise RuntimeError("production acceptance must use the application database role")
        await manager.draft(
            prompt, principal=principal, correlation_id=correlation, causation_id=causes[0]
        )
        await manager.evaluate(
            regression, principal=principal, correlation_id=correlation, causation_id=causes[1]
        )
        await manager.promote(
            reference, principal=principal, correlation_id=correlation, causation_id=causes[2]
        )
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed_diagnosis_prompt())
