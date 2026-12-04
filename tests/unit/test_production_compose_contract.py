"""Static tests for the production control-plane Compose safety boundary."""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from agentops_incident_commander import production_compose_contract as contract


def test_acceptance_override_can_only_add_api_scoped_oidc_ca() -> None:
    value = yaml.safe_load(
        (contract.repository_root() / "compose.production.acceptance.yaml").read_text(
            encoding="utf-8"
        )
    )

    assert value == {
        "services": {
            "api": {
                "environment": {"AGENTOPS_OIDC_CA_FILE": "/run/acceptance/ca.pem"},
                "volumes": [
                    {
                        "type": "bind",
                        "source": "${AGENTOPS_ACCEPTANCE_CA_FILE:?set AGENTOPS_ACCEPTANCE_CA_FILE}",
                        "target": "/run/acceptance/ca.pem",
                        "read_only": True,
                    }
                ],
            }
        }
    }


@pytest.fixture(scope="module")
def rendered_config() -> dict[str, object]:
    """Render the checked-in production topology once with sentinel-only secret files."""
    return contract.render_production_compose_config(
        contract.repository_root(),
        {"PRODUCTION_COMPOSE_CONTRACT_MARKER": "present"},
    )


def test_checked_in_production_compose_contract_is_valid(
    rendered_config: dict[str, object],
) -> None:
    assert contract.validate_production_compose_config(rendered_config) == ()


@pytest.fixture(scope="module")
def rendered_diagnosis_config() -> dict[str, object]:
    return contract.render_production_compose_config(
        contract.repository_root(), diagnosis_enabled=True
    )


def test_diagnosis_override_preserves_the_production_boundary(
    rendered_config: dict[str, object], rendered_diagnosis_config: dict[str, object]
) -> None:
    assert (
        contract.validate_production_compose_config(
            rendered_diagnosis_config, diagnosis_enabled=True
        )
        == ()
    )
    before, after = rendered_config["services"], rendered_diagnosis_config["services"]
    assert isinstance(before, dict) and isinstance(after, dict)
    assert {name: service for name, service in before.items() if name != "worker"} == {
        name: service for name, service in after.items() if name != "worker"
    }


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ("api_secret", "service api secrets"),
        ("secret_target", "must mount at their configured path"),
        ("inline_settings", "must use a file secret"),
        ("foreign_environment", "only the configured Worker"),
        ("bad_tenant", "mounted Diagnosis file and valid tenant"),
        ("internal_egress", "dedicated external network"),
        ("shared_egress", "dedicated external network"),
    ],
)
def test_diagnosis_override_rejects_unsafe_authority_changes(
    rendered_diagnosis_config: dict[str, object], mutation: str, reason: str
) -> None:
    config = copy.deepcopy(rendered_diagnosis_config)
    services, networks = config["services"], config["networks"]
    assert isinstance(services, dict) and isinstance(networks, dict)
    worker, api = services["worker"], services["api"]
    if mutation == "api_secret":
        api["secrets"].append(worker["secrets"][-1])
    elif mutation == "secret_target":
        worker["secrets"][-1]["target"] = "/run/secrets/incorrect-path"
    elif mutation == "inline_settings":
        worker["environment"]["AGENTOPS_WORKER_DIAGNOSIS"] = "fixture-invalid"
    elif mutation == "foreign_environment":
        api["environment"][contract.DIAGNOSIS_TENANT_SETTING] = "unrelated-tenant"
    elif mutation == "bad_tenant":
        worker["environment"][contract.DIAGNOSIS_TENANT_SETTING] = "bad tenant"
    elif mutation == "internal_egress":
        networks[contract.DIAGNOSIS_NETWORK]["external"] = False
    else:
        networks[contract.DIAGNOSIS_NETWORK]["name"] = networks["web"]["name"]
    assert any(
        reason in violation
        for violation in contract.validate_production_compose_config(config, diagnosis_enabled=True)
    )


def test_process_roles_and_database_authority_are_separate(
    rendered_config: dict[str, object],
) -> None:
    services = rendered_config["services"]
    assert isinstance(services, dict)

    migrate = services["migrate"]
    api = services["api"]
    worker = services["worker"]
    console = services["console"]
    assert all(isinstance(item, dict) for item in (migrate, api, worker, console))

    assert migrate["command"] == ["agentops-migrate"]
    assert api["command"] == ["agentops-api"]
    assert worker["command"] == ["agentops-worker"]
    assert console["command"] == ["node", "server.js"]
    assert [item["source"] for item in migrate["secrets"]] == ["database_owner_url"]
    assert [item["source"] for item in api["secrets"]] == [
        "database_runtime_url",
        "oidc_client_secret",
        "artifact_keys",
    ]
    assert [item["source"] for item in worker["secrets"]] == [
        "database_runtime_url",
        "artifact_keys",
    ]
    assert not console.get("secrets")
    assert api["user"] == worker["user"] == migrate["user"] == "10001:10001"
    assert console["user"] == "1000:1000"
    assert worker["environment"]["AGENTOPS_RECOVERY_MUTATION_ENABLED"] == "false"
    assert set(services["postgres"]["cap_add"]) == {
        "CHOWN",
        "DAC_OVERRIDE",
        "FOWNER",
        "KILL",
        "SETGID",
        "SETUID",
    }
    for name in set(services) - {"postgres"}:
        assert not services[name].get("cap_add")


def test_oidc_same_origin_and_external_egress_are_explicit(
    rendered_config: dict[str, object],
) -> None:
    services = rendered_config["services"]
    assert isinstance(services, dict)
    api = services["api"]
    console = services["console"]
    assert isinstance(api, dict) and isinstance(console, dict)

    oidc_names = {
        "AGENTOPS_OIDC_ISSUER",
        "AGENTOPS_OIDC_AUDIENCE",
        "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT",
        "AGENTOPS_OIDC_TOKEN_ENDPOINT",
        "AGENTOPS_OIDC_JWKS_URL",
        "AGENTOPS_OIDC_CLIENT_ID",
        "AGENTOPS_OIDC_CLIENT_SECRET_FILE",
        "AGENTOPS_OIDC_REDIRECT_URI",
    }
    assert oidc_names <= set(api["environment"])
    assert set(api["networks"]) == {"web", "data", "telemetry-ingest", "identity-egress"}
    assert console["environment"]["AGENTOPS_INTERNAL_API_URL"] == "http://api:8000"
    assert set(console["networks"]) == {"edge", "web"}
    assert not api.get("ports")
    assert not services["worker"].get("ports")
    assert console["ports"][0]["host_ip"] == "127.0.0.1"


def test_migration_and_readiness_gate_process_startup(
    rendered_config: dict[str, object],
) -> None:
    services = rendered_config["services"]
    assert isinstance(services, dict)

    assert services["migrate"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert services["api"]["depends_on"]["migrate"]["condition"] == (
        "service_completed_successfully"
    )
    assert services["worker"]["depends_on"]["migrate"]["condition"] == (
        "service_completed_successfully"
    )
    assert services["console"]["depends_on"]["api"]["condition"] == "service_healthy"
    assert "/readyz" in services["api"]["healthcheck"]["test"][-1]
    assert services["worker"]["healthcheck"]["test"] == [
        "CMD",
        "agentops-database-ready",
    ]
    assert services["migrate"]["restart"] == "no"
    assert not services["migrate"].get("healthcheck")


def test_observability_has_no_lateral_application_or_host_path(
    rendered_config: dict[str, object],
) -> None:
    services = rendered_config["services"]
    assert isinstance(services, dict)

    for name in ("prometheus", "loki", "tempo"):
        assert set(services[name]["networks"]) == {"observability"}
        assert not services[name].get("ports")
    assert set(services["otel-collector"]["networks"]) == {
        "telemetry-ingest",
        "observability",
    }
    assert set(services["grafana"]["networks"]) == {
        "observability",
        "observability-edge",
    }
    assert services["grafana"]["environment"]["GF_AUTH_ANONYMOUS_ENABLED"] == "false"
    assert services["grafana"]["ports"][0]["host_ip"] == "127.0.0.1"


def test_postgres_bootstrap_creates_only_fixed_non_owner_runtime_role() -> None:
    script = (
        contract.repository_root() / "config" / "postgres" / "init-control-plane-runtime-role.sh"
    ).read_text(encoding="utf-8")

    assert "agentops_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE" in script
    assert "NOINHERIT NOREPLICATION NOBYPASSRLS" in script
    assert "/run/secrets/postgres_runtime_password" in script
    assert "ALTER ROLE agentops_runtime" in script
    assert "GRANT " not in script
    assert "AGENTOPS_DATABASE_URL" not in script


def test_validation_reports_every_mutated_safety_boundary(
    rendered_config: dict[str, object],
) -> None:
    invalid = copy.deepcopy(rendered_config)
    services = invalid["services"]
    assert isinstance(services, dict)
    api = services["api"]
    worker = services["worker"]
    migrate = services["migrate"]
    assert isinstance(api, dict) and isinstance(worker, dict) and isinstance(migrate, dict)

    api.update(
        {
            "image": "agentops:latest",
            "read_only": False,
            "init": False,
            "cap_drop": [],
            "cap_add": ["SYS_ADMIN"],
            "security_opt": [],
            "privileged": True,
            "cpus": 0,
            "mem_limit": 0,
            "pids_limit": 0,
            "stop_grace_period": None,
            "healthcheck": {},
            "user": "0:0",
            "command": ["agentops-worker"],
            "networks": {},
            "ports": [{"host_ip": "0.0.0.0"}],
            "depends_on": {},
        }
    )
    api["secrets"].append({"source": "database_owner_url", "target": "/tmp/owner"})
    api["volumes"] = [{"source": "postgres_data", "target": "/data"}]
    api["configs"] = [{"source": "loki_config", "target": "/tmp/loki"}]
    api["tmpfs"] = ["mode=1777"]
    api["environment"] = {
        "AGENTOPS_DATABASE_URL_FILE": "/run/secrets/database_owner_url",
        "AGENTOPS_AUTH_MODE": "header",
        "UNSAFE_PASSWORD": "plain-text",
    }
    worker["environment"]["AGENTOPS_RECOVERY_MUTATION_ENABLED"] = "true"
    worker["environment"]["AGENTOPS_DATABASE_URL_FILE"] = "/run/secrets/database_owner_url"
    migrate["restart"] = "always"
    migrate["environment"] = {"AGENTOPS_DATABASE_URL": "unsafe"}
    services["unexpected"] = "invalid"
    invalid["networks"] = {}
    invalid["volumes"] = {}
    invalid["secrets"] = {}
    invalid["configs"] = {}

    violations = contract.validate_production_compose_config(invalid)

    assert "services must match the production control-plane topology" in violations
    assert "service unexpected must be an object" in violations
    assert "service api must use an immutable digest image" in violations
    assert "service api must use read-only rootfs and init" in violations
    assert "service api must drop all Linux capabilities" in violations
    assert "service api added capabilities must match its bootstrap need" in violations
    assert "service api must disable privilege escalation" in violations
    assert "service api must not be privileged" in violations
    assert "service api must use its non-root runtime identity" in violations
    assert "service api command must match its process role" in violations
    assert "service api networks must match its least-privilege paths" in violations
    assert "service api secrets must match its authority allowlist" in violations
    assert "service api volumes must match its writable-store allowlist" in violations
    assert "service api configs must match its read-only allowlist" in violations
    assert "service api tmpfs must match its writable-path allowlist" in violations
    assert "service api startup dependencies must match the safety order" in violations
    assert "service api published ports must bind to loopback" in violations
    assert "service api credentials must use file secrets" in violations
    assert "API must declare the complete production OIDC boundary" in violations
    assert "API must use only the runtime database URL" in violations
    assert "worker recovery mutation must remain disabled" in violations
    assert "worker must use only the runtime database URL" in violations
    assert "migrator alone must use the owner database URL" in violations
    assert "service migrate must remain one-shot" in violations
    assert "service api must not enable test/auth bypass settings" in violations
    assert "networks must match the production topology" in violations
    assert "named volumes must match the production durable stores" in violations
    assert "secrets must match the production credential allowlist" in violations
    assert "configs must match the production read-only allowlist" in violations


def test_validation_rejects_malformed_roots_and_secret_content(
    rendered_config: dict[str, object],
) -> None:
    assert contract.validate_production_compose_config({"services": []}) == (
        "services must be an object",
    )
    invalid = copy.deepcopy(rendered_config)
    invalid["x-leak"] = "production-compose-contract-sentinel"
    assert "rendered production config must not expose secret values" in (
        contract.validate_production_compose_config(invalid)
    )


def test_validation_handles_malformed_nested_shapes(
    rendered_config: dict[str, object],
) -> None:
    invalid = copy.deepcopy(rendered_config)
    services = invalid["services"]
    networks = invalid["networks"]
    assert isinstance(services, dict) and isinstance(networks, dict)
    services["api"]["environment"] = []
    services["worker"]["environment"] = []
    services["console"]["environment"] = {}
    services["migrate"]["depends_on"] = []
    networks["data"]["internal"] = False
    networks["edge"]["internal"] = True
    invalid["secrets"] = []
    invalid["configs"] = []

    violations = contract.validate_production_compose_config(invalid)

    assert "service api environment must be an object" in violations
    assert "service worker environment must be an object" in violations
    assert "service migrate startup dependencies must match the safety order" in violations
    assert "console must use the same-origin internal API route" in violations
    assert "network data must be internal" in violations
    assert "network edge must permit its explicit edge path" in violations


def test_validation_treats_optional_null_maps_as_absent(
    rendered_config: dict[str, object],
) -> None:
    nullable = copy.deepcopy(rendered_config)
    services = nullable["services"]
    assert isinstance(services, dict)
    services["loki"]["depends_on"] = None
    services["tempo"]["environment"] = None

    assert contract.validate_production_compose_config(nullable) == ()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (FileNotFoundError(), "docker executable not found"),
        (subprocess.TimeoutExpired(cmd=("docker",), timeout=30), "timed out"),
    ],
)
def test_render_reports_process_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
) -> None:
    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise error

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(contract.ProductionComposeConfigurationError, match=message):
        contract.render_production_compose_config(tmp_path)


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (subprocess.CompletedProcess([], 7, "", "bad compose"), "exit code 7"),
        (subprocess.CompletedProcess([], 0, "not-json", ""), "invalid JSON"),
        (subprocess.CompletedProcess([], 0, json.dumps([]), ""), "root must be an object"),
    ],
)
def test_render_rejects_failed_or_invalid_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: subprocess.CompletedProcess[str],
    message: str,
) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    with pytest.raises(contract.ProductionComposeConfigurationError, match=message):
        contract.render_production_compose_config(tmp_path)


def test_main_outcomes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(contract, "render_production_compose_config", lambda root, **kwargs: {})
    monkeypatch.setattr(contract, "validate_production_compose_config", lambda config, **kwargs: ())
    assert contract.main() == 0
    assert "passed services=10" in capsys.readouterr().out

    monkeypatch.setattr(
        contract,
        "validate_production_compose_config",
        lambda config, *, diagnosis_enabled: ("first", "second") if diagnosis_enabled else (),
    )
    assert contract.main() == 1
    assert "failed violations=2" in capsys.readouterr().err
    assert contract.main(("unexpected",)) == 2
    assert "configuration-error" in capsys.readouterr().err

    monkeypatch.setattr(
        contract,
        "render_production_compose_config",
        lambda root, **kwargs: (_ for _ in ()).throw(
            contract.ProductionComposeConfigurationError("bad")
        ),
    )
    assert contract.main() == 2
    assert "configuration-error" in capsys.readouterr().err
