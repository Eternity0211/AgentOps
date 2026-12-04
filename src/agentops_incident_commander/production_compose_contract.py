"""Fail-closed validation for the production control-plane Compose topology."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


class ProductionComposeConfigurationError(RuntimeError):
    """Production Compose could not be rendered into a trustworthy model."""


EXPECTED_SERVICES = {
    "postgres",
    "migrate",
    "api",
    "worker",
    "console",
    "prometheus",
    "loki",
    "tempo",
    "otel-collector",
    "grafana",
}
EXPECTED_NETWORKS = {
    "edge",
    "web",
    "data",
    "telemetry-ingest",
    "identity-egress",
    "observability",
    "observability-edge",
}
INTERNAL_NETWORKS = {"web", "data", "telemetry-ingest", "observability"}
EXTERNAL_NETWORKS = {"edge", "identity-egress", "observability-edge"}
DIAGNOSIS_NETWORK = "diagnosis-egress"
DIAGNOSIS_SECRET = "worker_diagnosis"
DIAGNOSIS_FILE_SETTING = "AGENTOPS_WORKER_DIAGNOSIS_FILE"
DIAGNOSIS_TENANT_SETTING = "AGENTOPS_WORKER_INVESTIGATION_TENANT"
EXPECTED_VOLUMES = {
    "postgres_data",
    "prometheus_data",
    "loki_data",
    "tempo_data",
    "grafana_data",
}
EXPECTED_SECRETS = {
    "postgres_owner_password": "owner-password.txt",
    "postgres_runtime_password": "runtime-password.txt",
    "database_owner_url": "owner-url.txt",
    "database_runtime_url": "runtime-url.txt",
    "oidc_client_secret": "oidc-secret.txt",
    "artifact_keys": "artifact-keys.json",
    "grafana_admin_password": "grafana-password.txt",
}
EXPECTED_SERVICE_NETWORKS = {
    "postgres": {"data"},
    "migrate": {"data"},
    "api": {"web", "data", "telemetry-ingest", "identity-egress"},
    "worker": {"data", "telemetry-ingest"},
    "console": {"edge", "web"},
    "prometheus": {"observability"},
    "loki": {"observability"},
    "tempo": {"observability"},
    "otel-collector": {"telemetry-ingest", "observability"},
    "grafana": {"observability", "observability-edge"},
}
EXPECTED_SERVICE_SECRETS = {
    "postgres": ("postgres_owner_password", "postgres_runtime_password"),
    "migrate": ("database_owner_url",),
    "api": ("database_runtime_url", "oidc_client_secret", "artifact_keys"),
    "worker": ("database_runtime_url", "artifact_keys"),
    "console": (),
    "prometheus": (),
    "loki": (),
    "tempo": (),
    "otel-collector": (),
    "grafana": ("grafana_admin_password",),
}
EXPECTED_VOLUME_MOUNTS = {
    "postgres": (("postgres_data", "/var/lib/postgresql"),),
    "migrate": (),
    "api": (),
    "worker": (),
    "console": (),
    "prometheus": (("prometheus_data", "/prometheus"),),
    "loki": (("loki_data", "/loki"),),
    "tempo": (("tempo_data", "/var/tempo"),),
    "otel-collector": (),
    "grafana": (("grafana_data", "/var/lib/grafana"),),
}
EXPECTED_CONFIG_MOUNTS = {
    "postgres": (
        ("postgres_runtime_role_init", "/docker-entrypoint-initdb.d/10-agentops-runtime-role.sh"),
    ),
    "migrate": (),
    "api": (),
    "worker": (),
    "console": (),
    "prometheus": (
        ("prometheus_config", "/etc/prometheus/prometheus.yml"),
        ("prometheus_alert_rules", "/etc/prometheus/rules/agentops-alerts.yml"),
    ),
    "loki": (("loki_config", "/etc/loki/config.yml"),),
    "tempo": (("tempo_config", "/etc/tempo/config.yml"),),
    "otel-collector": (("otel_collector_config", "/etc/otelcol-contrib/config.yml"),),
    "grafana": (
        ("grafana_datasources", "/etc/grafana/provisioning/datasources/agentops.yml"),
        ("grafana_dashboard_provider", "/etc/grafana/provisioning/dashboards/agentops.yml"),
        ("grafana_diagnosed_dashboard", "/etc/grafana/dashboards/diagnosed-system.json"),
        ("grafana_control_plane_dashboard", "/etc/grafana/dashboards/agent-platform.json"),
    ),
}
EXPECTED_TMPFS = {
    "postgres": (
        "/tmp:size=32m,mode=1777",
        "/var/run/postgresql:size=16m,uid=999,gid=999,mode=3775",
    ),
    "migrate": ("/tmp:size=16m,mode=1777",),
    "api": ("/tmp:size=16m,mode=1777",),
    "worker": ("/tmp:size=16m,mode=1777",),
    "console": (
        "/tmp:size=32m,mode=1777",
        "/app/.next/cache:size=64m,uid=1000,gid=1000,mode=0750",
    ),
    "prometheus": ("/tmp:size=16m,mode=1777",),
    "loki": ("/tmp:size=16m,mode=1777",),
    "tempo": ("/tmp:size=16m,mode=1777",),
    "otel-collector": ("/tmp:size=16m,mode=1777",),
    "grafana": ("/tmp:size=16m,mode=1777",),
}
EXPECTED_COMMANDS = {
    "migrate": ("agentops-migrate",),
    "api": ("agentops-api",),
    "worker": ("agentops-worker",),
    "console": ("node", "server.js"),
}
EXPECTED_USERS = {
    "migrate": "10001:10001",
    "api": "10001:10001",
    "worker": "10001:10001",
    "console": "1000:1000",
}
EXPECTED_ADDED_CAPABILITIES = {
    "postgres": {"CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "SETGID", "SETUID"},
}
EXPECTED_DEPENDENCIES = {
    "postgres": {},
    "migrate": {"postgres": "service_healthy"},
    "api": {"migrate": "service_completed_successfully"},
    "worker": {"migrate": "service_completed_successfully"},
    "console": {"api": "service_healthy"},
    "prometheus": {},
    "loki": {},
    "tempo": {},
    "otel-collector": {"loki": "service_healthy", "tempo": "service_healthy"},
    "grafana": {
        "prometheus": "service_healthy",
        "loki": "service_healthy",
        "tempo": "service_healthy",
    },
}
EXPECTED_CONFIG_FILES = {
    "postgres_runtime_role_init": "init-control-plane-runtime-role.sh",
    "prometheus_config": "prometheus.yml",
    "prometheus_alert_rules": "alerts.yml",
    "loki_config": "loki.yml",
    "tempo_config": "tempo.yml",
    "otel_collector_config": "otel-collector.yml",
    "grafana_datasources": "datasources.yml",
    "grafana_dashboard_provider": "dashboards.yml",
    "grafana_diagnosed_dashboard": "diagnosed-system.json",
    "grafana_control_plane_dashboard": "agent-platform.json",
}
DIGEST_IMAGE = re.compile(r"^[^\s:@]+(?:/[^\s:@]+)*(?::[^\s@]+)?@sha256:[0-9a-f]{64}$")


def repository_root() -> Path:
    """Return the source checkout that owns the production Compose file."""
    return Path(__file__).resolve().parents[2]


def render_production_compose_config(
    root: Path,
    source_environment: Mapping[str, str] | None = None,
    *,
    diagnosis_enabled: bool = False,
) -> dict[str, Any]:
    """Render production Compose with sentinel paths, never usable credentials."""
    environment = dict(os.environ)
    if source_environment is not None:
        environment.update(source_environment)
    docker_config = root / ".docker-config"
    docker_config.mkdir(exist_ok=True)
    contract_secrets = docker_config / "production-compose-secrets"
    contract_secrets.mkdir(exist_ok=True)
    secret_paths = {
        name: contract_secrets / filename
        for name, filename in (
            ("AGENTOPS_POSTGRES_OWNER_PASSWORD_FILE", "owner-password.txt"),
            ("AGENTOPS_POSTGRES_RUNTIME_PASSWORD_FILE", "runtime-password.txt"),
            ("AGENTOPS_DATABASE_OWNER_URL_FILE", "owner-url.txt"),
            ("AGENTOPS_DATABASE_RUNTIME_URL_FILE", "runtime-url.txt"),
            ("AGENTOPS_OIDC_CLIENT_SECRET_FILE", "oidc-secret.txt"),
            ("AGENTOPS_ARTIFACT_KEYS_FILE", "artifact-keys.json"),
            ("GRAFANA_ADMIN_PASSWORD_FILE", "grafana-password.txt"),
        )
    }
    if diagnosis_enabled:
        secret_paths[DIAGNOSIS_FILE_SETTING] = contract_secrets / "worker-diagnosis.json"
        environment.update(
            {
                DIAGNOSIS_TENANT_SETTING: "tenant-production",
                "AGENTOPS_WORKER_DIAGNOSIS_EGRESS_NETWORK": "agentops-diagnosis-approved-egress",
            }
        )
    for path in secret_paths.values():
        path.write_text("production-compose-contract-sentinel\n", encoding="utf-8")
    environment.update(
        {
            "DOCKER_CONFIG": str(docker_config),
            "AGENTOPS_CONTROL_PLANE_IMAGE": ("agentops-control-plane@sha256:" + "a" * 64),
            "AGENTOPS_CONSOLE_IMAGE": "agentops-console@sha256:" + "b" * 64,
            "AGENTOPS_RELEASE_VERSION": "1.0.0",
            "AGENTOPS_DATABASE_NAME": "agentops",
            "AGENTOPS_DATABASE_OWNER_USER": "agentops_owner",
            "AGENTOPS_WORKER_ID": "worker-production-1",
            "AGENTOPS_OIDC_ISSUER": "https://identity.example.test/realm",
            "AGENTOPS_OIDC_AUDIENCE": "agentops",
            "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT": ("https://identity.example.test/authorize"),
            "AGENTOPS_OIDC_TOKEN_ENDPOINT": "https://identity.example.test/token",
            "AGENTOPS_OIDC_JWKS_URL": "https://identity.example.test/jwks",
            "AGENTOPS_OIDC_CLIENT_ID": "agentops",
            "AGENTOPS_OIDC_REDIRECT_URI": ("https://console.example.test/auth/callback"),
            **{name: str(path) for name, path in secret_paths.items()},
        }
    )
    command = (
        "docker",
        "compose",
        "--file",
        "compose.production.yaml",
        *(("--file", "compose.production.diagnosis.yaml") if diagnosis_enabled else ()),
        "config",
        "--format",
        "json",
    )
    try:
        result = subprocess.run(
            command,
            cwd=root,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError as error:
        raise ProductionComposeConfigurationError("docker executable not found") from error
    except subprocess.TimeoutExpired as error:
        raise ProductionComposeConfigurationError("docker compose config timed out") from error
    if result.returncode != 0:
        diagnostic = result.stderr.strip() or "no diagnostic"
        raise ProductionComposeConfigurationError(
            f"docker compose config failed with exit code {result.returncode}: {diagnostic}"
        )
    try:
        rendered = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ProductionComposeConfigurationError("docker compose returned invalid JSON") from error
    if not isinstance(rendered, dict):
        raise ProductionComposeConfigurationError("docker compose JSON root must be an object")
    return rendered


def _dependency_conditions(service: Mapping[str, Any]) -> dict[str, str]:
    depends_on = service.get("depends_on", {})
    if depends_on is None:
        return {}
    if not isinstance(depends_on, dict):
        return {"<invalid>": "<invalid>"}
    return {
        name: value.get("condition", "") if isinstance(value, dict) else ""
        for name, value in depends_on.items()
    }


def _service(services: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = services.get(name, {})
    return value if isinstance(value, dict) else {}


def validate_production_compose_config(
    config: Mapping[str, Any], *, diagnosis_enabled: bool = False
) -> tuple[str, ...]:
    """Return every deterministic production-topology contract violation."""
    violations: list[str] = []
    services = config.get("services", {})
    if not isinstance(services, dict):
        return ("services must be an object",)
    if set(services) != EXPECTED_SERVICES:
        violations.append("services must match the production control-plane topology")

    for name, service in sorted(services.items()):
        if not isinstance(service, dict):
            violations.append(f"service {name} must be an object")
            continue
        image = service.get("image", "")
        if not isinstance(image, str) or DIGEST_IMAGE.fullmatch(image) is None:
            violations.append(f"service {name} must use an immutable digest image")
        if service.get("read_only") is not True or service.get("init") is not True:
            violations.append(f"service {name} must use read-only rootfs and init")
        if set(service.get("cap_drop", ())) != {"ALL"}:
            violations.append(f"service {name} must drop all Linux capabilities")
        if set(service.get("cap_add", ())) != EXPECTED_ADDED_CAPABILITIES.get(name, set()):
            violations.append(f"service {name} added capabilities must match its bootstrap need")
        if "no-new-privileges:true" not in service.get("security_opt", ()):
            violations.append(f"service {name} must disable privilege escalation")
        if service.get("privileged") is True:
            violations.append(f"service {name} must not be privileged")
        for resource in ("cpus", "mem_limit", "pids_limit"):
            if not service.get(resource):
                violations.append(f"service {name} must bound {resource}")
        if not service.get("stop_grace_period"):
            violations.append(f"service {name} must bound shutdown")
        if name == "migrate":
            if service.get("restart") not in ("no", "none"):
                violations.append("service migrate must remain one-shot")
        else:
            healthcheck = service.get("healthcheck")
            if not isinstance(healthcheck, dict) or not healthcheck.get("test"):
                violations.append(f"service {name} must declare a healthcheck")
        if name in EXPECTED_USERS and str(service.get("user", "")) != EXPECTED_USERS[name]:
            violations.append(f"service {name} must use its non-root runtime identity")
        if (
            name in EXPECTED_COMMANDS
            and tuple(service.get("command", ())) != EXPECTED_COMMANDS[name]
        ):
            violations.append(f"service {name} command must match its process role")
        expected_networks = EXPECTED_SERVICE_NETWORKS.get(name, set())
        expected_secrets = EXPECTED_SERVICE_SECRETS.get(name, ())
        if diagnosis_enabled and name == "worker":
            expected_networks = expected_networks | {DIAGNOSIS_NETWORK}
            expected_secrets = (*expected_secrets, DIAGNOSIS_SECRET)
        if set(service.get("networks", {})) != expected_networks:
            violations.append(f"service {name} networks must match its least-privilege paths")
        secrets = tuple(item.get("source") for item in service.get("secrets", ()))
        if secrets != expected_secrets:
            violations.append(f"service {name} secrets must match its authority allowlist")
        for item in service.get("secrets", ()):
            if not str(item.get("target", "")).startswith("/run/secrets/"):
                violations.append(f"service {name} secrets must mount below /run/secrets")
            if item.get("source") == DIAGNOSIS_SECRET and item.get("target") != (
                f"/run/secrets/{DIAGNOSIS_SECRET}"
            ):
                violations.append("Worker Diagnosis settings must mount at their configured path")
        volumes = tuple(
            (item.get("source"), item.get("target")) for item in service.get("volumes", ())
        )
        if volumes != EXPECTED_VOLUME_MOUNTS.get(name, ()):
            violations.append(f"service {name} volumes must match its writable-store allowlist")
        configs = tuple(
            (item.get("source"), item.get("target")) for item in service.get("configs", ())
        )
        if configs != EXPECTED_CONFIG_MOUNTS.get(name, ()):
            violations.append(f"service {name} configs must match its read-only allowlist")
        if tuple(service.get("tmpfs", ())) != EXPECTED_TMPFS.get(name, ()):
            violations.append(f"service {name} tmpfs must match its writable-path allowlist")
        if _dependency_conditions(service) != EXPECTED_DEPENDENCIES.get(name, {}):
            violations.append(f"service {name} startup dependencies must match the safety order")
        for port in service.get("ports", ()):
            if port.get("host_ip") != "127.0.0.1":
                violations.append(f"service {name} published ports must bind to loopback")
        environment = service.get("environment", {})
        if environment is None:
            environment = {}
        if not isinstance(environment, dict):
            violations.append(f"service {name} environment must be an object")
            continue
        diagnosis_settings = {DIAGNOSIS_FILE_SETTING, DIAGNOSIS_TENANT_SETTING}
        if "AGENTOPS_WORKER_DIAGNOSIS" in environment:
            violations.append("Worker Diagnosis settings must use a file secret")
        if diagnosis_enabled and name == "worker":
            tenant = environment.get(DIAGNOSIS_TENANT_SETTING)
            if (
                environment.get(DIAGNOSIS_FILE_SETTING) != f"/run/secrets/{DIAGNOSIS_SECRET}"
                or not isinstance(tenant, str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", tenant) is None
            ):
                violations.append("Worker must specify a mounted Diagnosis file and valid tenant")
        elif set(environment) & diagnosis_settings:
            violations.append("only the configured Worker may receive Diagnosis settings")
        for key, value in environment.items():
            if ("PASSWORD" in key or "SECRET" in key) and (
                not key.endswith("FILE") or not str(value).startswith("/run/secrets/")
            ):
                violations.append(f"service {name} credentials must use file secrets")

    if tuple(_service(services, "api").get("ports", ())) or tuple(
        _service(services, "worker").get("ports", ())
    ):
        violations.append("API and worker must not publish host ports")
    published = {
        name
        for name, service in services.items()
        if isinstance(service, dict) and service.get("ports")
    }
    if published != {"console", "grafana"}:
        violations.append("only console and Grafana may publish loopback ports")

    api_environment = _service(services, "api").get("environment", {})
    if isinstance(api_environment, dict):
        required_oidc = {
            "AGENTOPS_OIDC_ISSUER",
            "AGENTOPS_OIDC_AUDIENCE",
            "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT",
            "AGENTOPS_OIDC_TOKEN_ENDPOINT",
            "AGENTOPS_OIDC_JWKS_URL",
            "AGENTOPS_OIDC_CLIENT_ID",
            "AGENTOPS_OIDC_CLIENT_SECRET_FILE",
            "AGENTOPS_OIDC_REDIRECT_URI",
        }
        if not required_oidc <= set(api_environment):
            violations.append("API must declare the complete production OIDC boundary")
        if api_environment.get("AGENTOPS_DATABASE_URL_FILE") != "/run/secrets/database_runtime_url":
            violations.append("API must use only the runtime database URL")
    worker_environment = _service(services, "worker").get("environment", {})
    for name, environment in (("API", api_environment), ("worker", worker_environment)):
        if (
            not isinstance(environment, dict)
            or environment.get("AGENTOPS_ARTIFACT_KEYS_FILE") != "/run/secrets/artifact_keys"
            or "AGENTOPS_ARTIFACT_KEYS" in environment
        ):
            violations.append(f"{name} must use the mounted Artifact key file")
    if isinstance(worker_environment, dict):
        if worker_environment.get("AGENTOPS_RECOVERY_MUTATION_ENABLED") != "false":
            violations.append("worker recovery mutation must remain disabled")
        if worker_environment.get("AGENTOPS_DATABASE_URL_FILE") != (
            "/run/secrets/database_runtime_url"
        ):
            violations.append("worker must use only the runtime database URL")
    migrate_environment = _service(services, "migrate").get("environment", {})
    if not isinstance(migrate_environment, dict) or migrate_environment != {
        "AGENTOPS_DATABASE_URL_FILE": "/run/secrets/database_owner_url"
    }:
        violations.append("migrator alone must use the owner database URL")
    console_environment = _service(services, "console").get("environment", {})
    if (
        not isinstance(console_environment, dict)
        or console_environment.get("AGENTOPS_INTERNAL_API_URL") != "http://api:8000"
    ):
        violations.append("console must use the same-origin internal API route")

    forbidden_environment = {
        "AGENTOPS_AUTH_MODE",
        "AGENTOPS_ALLOW_HEADER_AUTH",
        "AGENTOPS_MOCK_AUTH",
        "AGENTOPS_GROUND_TRUTH_PATH",
    }
    for name, service in services.items():
        if isinstance(service, dict):
            environment = service.get("environment", {})
            if isinstance(environment, dict) and forbidden_environment & set(environment):
                violations.append(f"service {name} must not enable test/auth bypass settings")

    networks = config.get("networks", {})
    required_networks = EXPECTED_NETWORKS | ({DIAGNOSIS_NETWORK} if diagnosis_enabled else set())
    if not isinstance(networks, dict) or set(networks) != required_networks:
        violations.append("networks must match the production topology")
    else:
        for name in INTERNAL_NETWORKS:
            network = networks[name]
            if not isinstance(network, dict) or network.get("internal") is not True:
                violations.append(f"network {name} must be internal")
        for name in EXTERNAL_NETWORKS:
            network = networks[name]
            if not isinstance(network, dict) or network.get("internal") is True:
                violations.append(f"network {name} must permit its explicit edge path")
        if diagnosis_enabled:
            diagnosis_network = networks[DIAGNOSIS_NETWORK]
            if (
                not isinstance(diagnosis_network, dict)
                or diagnosis_network.get("external") is not True
                or not isinstance(diagnosis_network.get("name"), str)
                or not diagnosis_network["name"].strip()
                or any(
                    isinstance(network, dict) and network.get("name") == diagnosis_network["name"]
                    for name, network in networks.items()
                    if name != DIAGNOSIS_NETWORK
                )
            ):
                violations.append("Diagnosis egress must use a dedicated external network")
    if set(config.get("volumes", {})) != EXPECTED_VOLUMES:
        violations.append("named volumes must match the production durable stores")
    secrets = config.get("secrets", {})
    required_secrets = dict(EXPECTED_SECRETS)
    if diagnosis_enabled:
        required_secrets[DIAGNOSIS_SECRET] = "worker-diagnosis.json"
    for name, expected_filename in required_secrets.items():
        secret = secrets.get(name, {}) if isinstance(secrets, dict) else {}
        secret_file = secret.get("file") if isinstance(secret, dict) else None
        if not isinstance(secret_file, str) or Path(secret_file).name != expected_filename:
            violations.append(f"secret {name} must use local file {expected_filename}")
    if isinstance(secrets, dict) and set(secrets) != set(required_secrets):
        violations.append("secrets must match the production credential allowlist")
    configs = config.get("configs", {})
    for name, expected_filename in EXPECTED_CONFIG_FILES.items():
        item = configs.get(name, {}) if isinstance(configs, dict) else {}
        source_file = item.get("file") if isinstance(item, dict) else None
        if not isinstance(source_file, str) or Path(source_file).name != expected_filename:
            violations.append(f"config {name} must use repository file {expected_filename}")
    if isinstance(configs, dict) and set(configs) != set(EXPECTED_CONFIG_FILES):
        violations.append("configs must match the production read-only allowlist")
    rendered_text = json.dumps(config, sort_keys=True)
    if "production-compose-contract-sentinel" in rendered_text:
        violations.append("rendered production config must not expose secret values")
    return tuple(violations)


def main(argv: Sequence[str] | None = None) -> int:
    """Render and validate the production Compose boundary."""
    if argv:
        print(
            "[production-compose] configuration-error reason=arguments are not supported",
            file=sys.stderr,
        )
        return 2
    try:
        root = repository_root()
        violations = tuple(
            violation
            for enabled in (False, True)
            for violation in validate_production_compose_config(
                render_production_compose_config(root, diagnosis_enabled=enabled),
                diagnosis_enabled=enabled,
            )
        )
    except ProductionComposeConfigurationError as error:
        print(f"[production-compose] configuration-error reason={error}", file=sys.stderr)
        return 2
    if violations:
        for violation in violations:
            print(f"[production-compose] violation={violation}", file=sys.stderr)
        print(f"[production-compose] failed violations={len(violations)}", file=sys.stderr)
        return 1
    print(f"[production-compose] passed services={len(EXPECTED_SERVICES)}")
    return 0
