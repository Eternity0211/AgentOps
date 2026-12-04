"""File-backed settings for the built-in production Diagnosis worker."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from agentops_incident_commander.domain import (
    MAX_MODEL_COST_NANOUNITS,
    MAX_MODEL_TOKENS,
    PromptId,
    SemanticVersion,
)
from agentops_incident_commander.infrastructure.production_model_invoker import DeepSeekRateCard
from agentops_incident_commander.infrastructure.production_planning_context import (
    ProductionInvestigationScope,
)
from agentops_incident_commander.workflows import GraphBudgetState

from .config import (
    ConfigurationError,
    WorkerSettings,
    _file_value,
    _optional_bounded_file,
    _unique_settings,
)

_SETTING = "AGENTOPS_WORKER_DIAGNOSIS"
_Rate = Annotated[int, Field(ge=0, le=MAX_MODEL_COST_NANOUNITS // MAX_MODEL_TOKENS)]


class TelemetryReadSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    origin: str
    bearer_token: SecretStr | None = None


class TenantTelemetryReadSettings(TelemetryReadSettings):
    organization: str


class _DiagnosisDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["1.0.0"]
    environment: Literal["production", "staging"]
    services: Annotated[list[str], Field(min_length=1, max_length=256)]
    prompt_id: str
    model_api_key: SecretStr
    rate_card_version: str
    uncached_input_nanounits_per_million: _Rate
    cached_input_nanounits_per_million: _Rate
    output_nanounits_per_million: _Rate
    budgets: GraphBudgetState
    lineage_key_hex: SecretStr
    prometheus: TelemetryReadSettings
    loki: TenantTelemetryReadSettings
    tempo: TenantTelemetryReadSettings


@dataclass(frozen=True, slots=True)
class WorkerDiagnosisSettings:
    scope: ProductionInvestigationScope
    prompt_id: PromptId
    model_api_key: SecretStr
    rate_card: DeepSeekRateCard
    budgets: GraphBudgetState
    lineage_key_hex: SecretStr
    prometheus: TelemetryReadSettings
    loki: TenantTelemetryReadSettings
    tempo: TenantTelemetryReadSettings
    telemetry_ca_file: str | None

    @classmethod
    def load_optional(
        cls, environment: Mapping[str, str], worker: WorkerSettings
    ) -> WorkerDiagnosisSettings | None:
        if _SETTING in environment:
            raise ConfigurationError(f"{_SETTING} must be supplied through {_SETTING}_FILE")
        if f"{_SETTING}_FILE" not in environment:
            return None
        raw = _file_value(environment, _SETTING)
        if raw is None or worker.investigation_tenant is None or worker.artifacts is None:
            raise ConfigurationError("Worker Diagnosis requires a file, tenant, and Artifact keys")
        if worker.recovery_mutation_enabled:
            raise ConfigurationError("Worker Diagnosis requires recovery mutation to be disabled")
        try:
            document = _DiagnosisDocument.model_validate(
                json.loads(raw, object_pairs_hook=_unique_settings)
            )
            budgets = document.budgets
            if (
                budgets.max_tool_calls == 0
                or budgets.max_model_calls < 2
                or any(
                    (
                        budgets.used_steps,
                        budgets.used_replans,
                        budgets.used_tool_calls,
                        budgets.used_model_calls,
                        budgets.used_tokens,
                        budgets.used_cost_nanounits,
                    )
                )
            ):
                raise ValueError
            services = frozenset(document.services)
            key = document.lineage_key_hex.get_secret_value()
            if (
                len(services) != len(document.services)
                or len(key) != 64
                or len(bytes.fromhex(key)) != 32
            ):
                raise ValueError
            scope = ProductionInvestigationScope(
                worker.investigation_tenant, document.environment, services
            )
            return cls(
                scope,
                PromptId(document.prompt_id),
                document.model_api_key,
                DeepSeekRateCard(
                    SemanticVersion(document.rate_card_version),
                    document.uncached_input_nanounits_per_million,
                    document.cached_input_nanounits_per_million,
                    document.output_nanounits_per_million,
                ),
                budgets,
                document.lineage_key_hex,
                document.prometheus,
                document.loki,
                document.tempo,
                _optional_bounded_file(environment, "AGENTOPS_WORKER_TELEMETRY_CA_FILE"),
            )
        except (TypeError, ValueError, RecursionError):
            raise ConfigurationError(
                f"{_SETTING}_FILE contains invalid Diagnosis settings"
            ) from None
