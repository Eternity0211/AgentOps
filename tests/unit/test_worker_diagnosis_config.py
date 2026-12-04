"""Verify the built-in Worker's file-backed deployment contract."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agentops_incident_commander.apps import worker as worker_app
from agentops_incident_commander.apps.config import (
    ArtifactSettings,
    ConfigurationError,
    WorkerSettings,
)
from agentops_incident_commander.apps.diagnosis_config import WorkerDiagnosisSettings
from agentops_incident_commander.domain import OpaqueIdentifier, TenantId

_FILE_SETTING = "AGENTOPS_WORKER_DIAGNOSIS_FILE"


@pytest.fixture
def document() -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "environment": "production",
        "services": ["orders"],
        "prompt_id": "diagnosis",
        "model_api_key": "synthetic-provider-key",
        "rate_card_version": "1.0.0",
        "uncached_input_nanounits_per_million": 1_000_000,
        "cached_input_nanounits_per_million": 500_000,
        "output_nanounits_per_million": 2_000_000,
        "budgets": {
            "max_steps": 4,
            "used_steps": 0,
            "max_replans": 1,
            "used_replans": 0,
            "max_tool_calls": 4,
            "used_tool_calls": 0,
            "max_model_calls": 4,
            "used_model_calls": 0,
            "max_tokens": 8_000,
            "used_tokens": 0,
            "max_cost_nanounits": 8_000,
            "used_cost_nanounits": 0,
        },
        "lineage_key_hex": "a" * 64,
        "prometheus": {
            "origin": "https://metrics.example.test",
            "bearer_token": "synthetic-metrics-key",
        },
        "loki": {"origin": "https://logs.example.test", "organization": "orders"},
        "tempo": {"origin": "https://traces.example.test", "organization": "orders"},
    }


@pytest.fixture
def worker() -> WorkerSettings:
    active = OpaqueIdentifier("test")
    return WorkerSettings(
        "postgresql+asyncpg://unused@localhost/unused",
        "worker-test",
        0.05,
        artifacts=ArtifactSettings(active, ((active, b"b" * 32),)),
        investigation_tenant=TenantId("orders-tenant"),
    )


def test_production_diagnosis_settings_are_optional_and_hide_credentials(
    worker: WorkerSettings, tmp_path: Path, document: dict[str, Any]
) -> None:
    assert WorkerDiagnosisSettings.load_optional({}, worker) is None
    filename = tmp_path / "diagnosis.json"
    filename.write_text(json.dumps(document), encoding="utf-8")
    ca_bundle = tmp_path / "test-ca.pem"
    ca_bundle.write_text("Certificate parsing is owned by the runtime", encoding="utf-8")
    config = WorkerDiagnosisSettings.load_optional(
        {_FILE_SETTING: str(filename), "AGENTOPS_WORKER_TELEMETRY_CA_FILE": str(ca_bundle)}, worker
    )
    assert config is not None
    assert config.scope.tenant_id == worker.investigation_tenant
    assert config.scope.services == frozenset({"orders"})
    assert config.budgets.max_model_calls == 4
    assert config.telemetry_ca_file == str(ca_bundle)
    assert document["model_api_key"] not in repr(config)
    assert document["prometheus"]["bearer_token"] not in repr(config)
    assert document["lineage_key_hex"] not in repr(config)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"artifacts": None}, "requires a file, tenant, and Artifact keys"),
        ({"investigation_tenant": None}, "requires a file, tenant, and Artifact keys"),
        ({"recovery_mutation_enabled": True}, "requires recovery mutation"),
    ],
)
def test_production_diagnosis_requires_complete_worker_settings(
    worker: WorkerSettings,
    tmp_path: Path,
    document: dict[str, Any],
    override: dict[str, Any],
    message: str,
) -> None:
    filename = tmp_path / "diagnosis.json"
    filename.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ConfigurationError, match=message):
        WorkerDiagnosisSettings.load_optional(
            {_FILE_SETTING: str(filename)}, replace(worker, **override)
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("schema_version", "2.0.0"),
        ("model_api_key", {"plain": "synthetic-secret"}),
        ("uncached_input_nanounits_per_million", True),
        ("budgets", {}),
        ("services", ["orders", "orders"]),
        ("services", ["invalid service"]),
        ("lineage_key_hex", "z" * 64),
        ("prompt_id", "bad prompt identifier"),
        ("rate_card_version", "invalid"),
    ],
)
def test_production_diagnosis_rejects_malformed_documents(
    worker: WorkerSettings, tmp_path: Path, document: dict[str, Any], field: str, value: object
) -> None:
    filename = tmp_path / "diagnosis.json"
    filename.write_text(json.dumps({**document, field: value}), encoding="utf-8")
    with pytest.raises(ConfigurationError, match="contains invalid Diagnosis settings") as failure:
        WorkerDiagnosisSettings.load_optional({_FILE_SETTING: str(filename)}, worker)
    assert "synthetic-" not in str(failure.value)


def test_production_diagnosis_refuses_inline_blank_and_duplicate_settings(
    worker: WorkerSettings, tmp_path: Path
) -> None:
    with pytest.raises(ConfigurationError, match="must be supplied through"):
        WorkerDiagnosisSettings.load_optional({"AGENTOPS_WORKER_DIAGNOSIS": "private"}, worker)
    with pytest.raises(ConfigurationError, match="requires a file"):
        WorkerDiagnosisSettings.load_optional({_FILE_SETTING: " "}, worker)
    filename = tmp_path / "diagnosis.json"
    filename.write_text('{"schema_version":"1.0.0","schema_version":"1.0.0"}', encoding="utf-8")
    with pytest.raises(ConfigurationError, match="contains invalid Diagnosis settings"):
        WorkerDiagnosisSettings.load_optional({_FILE_SETTING: str(filename)}, worker)


@pytest.mark.parametrize(
    ("field", "value"), [("used_steps", 1), ("max_model_calls", 1), ("max_tool_calls", 0)]
)
def test_production_diagnosis_requires_pristine_runnable_budgets(
    worker: WorkerSettings, tmp_path: Path, document: dict[str, Any], field: str, value: int
) -> None:
    document["budgets"][field] = value
    filename = tmp_path / "diagnosis.json"
    filename.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ConfigurationError, match="contains invalid Diagnosis settings"):
        WorkerDiagnosisSettings.load_optional({_FILE_SETTING: str(filename)}, worker)


def test_worker_main_selects_configured_production_runtime(
    tmp_path: Path, document: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = tmp_path / "diagnosis.json"
    deployment.write_text(json.dumps(document), encoding="utf-8")
    artifact_keys = tmp_path / "artifact-keys.json"
    artifact_keys.write_text(
        json.dumps({"write_key": "test", "keys": {"test": "b" * 64}}), encoding="utf-8"
    )
    monkeypatch.setattr(
        "agentops_incident_commander.apps.worker.os.environ",
        {
            "AGENTOPS_DATABASE_URL": "postgresql+asyncpg://unused@localhost/unused",
            "AGENTOPS_WORKER_ID": "production-diagnosis",
            "AGENTOPS_WORKER_INVESTIGATION_TENANT": "orders-tenant",
            "AGENTOPS_ARTIFACT_KEYS_FILE": str(artifact_keys),
            _FILE_SETTING: str(deployment),
        },
    )
    events: list[str] = []
    storage = object()
    runtime = object()

    @contextmanager
    def open_storage(*_: object, **__: object) -> Iterator[object]:
        events.append("storage-open")
        yield storage
        events.append("storage-closed")

    @asynccontextmanager
    async def open_runtime(
        settings: WorkerSettings, selected_storage: object, diagnosis: WorkerDiagnosisSettings
    ) -> AsyncIterator[object]:
        assert selected_storage is storage
        assert settings.investigation_tenant == diagnosis.scope.tenant_id
        events.append("runtime-open")
        yield runtime
        events.append("runtime-closed")

    async def run_process(
        settings: WorkerSettings, factory: worker_app.InvestigationRuntimeFactory
    ) -> None:
        async with factory(settings) as selected:
            assert selected is runtime
            events.append("poll")

    monkeypatch.setattr(worker_app, "open_postgres_artifact_storage", open_storage)
    monkeypatch.setattr(worker_app, "open_production_diagnosis_runtime", open_runtime)
    monkeypatch.setattr(worker_app, "_run_process", run_process)
    with pytest.raises(ConfigurationError, match="cannot be combined with an injected runtime"):
        worker_app.main(artifact_investigation_runtime_factory=lambda *_: pytest.fail())
    assert events == []
    assert worker_app.main() == 0
    assert events == ["storage-open", "runtime-open", "poll", "runtime-closed", "storage-closed"]
