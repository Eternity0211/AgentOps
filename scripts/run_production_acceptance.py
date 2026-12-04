"""Run the disposable production OIDC/Compose/browser acceptance rehearsal."""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

PROJECT_NAME = "agentops-production-acceptance"
CONSOLE_HTTP_PORT = 3900
CONSOLE_HTTPS_PORT = 3943
OIDC_HTTPS_PORT = 3944
GRAFANA_PORT = 3901


class AcceptanceFailure(RuntimeError):
    """A sanitized acceptance prerequisite or command failed."""


def repository_root() -> Path:
    """Return the checkout that owns this runner."""
    return Path(__file__).resolve().parents[1]


def _run(
    arguments: Sequence[str],
    *,
    cwd: Path,
    environment: Mapping[str, str] | None = None,
    timeout_seconds: int,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        tuple(arguments),
        cwd=cwd,
        env=None if environment is None else dict(environment),
        check=False,
        text=True,
        timeout=timeout_seconds,
    )
    if result.returncode != 0:
        raise AcceptanceFailure(f"acceptance command failed: {arguments[0]} {arguments[1]}")
    return result


def _write_secret(path: Path, value: str) -> None:
    path.write_bytes(value.encode("utf-8") + b"\n")


def _generate_ephemeral_tls(directory: Path) -> tuple[Path, Path, Path]:
    now = dt.datetime.now(dt.UTC)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AgentOps acceptance CA")])
    ca_certificate = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(hours=4))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "AgentOps acceptance endpoints")]
    )
    server_certificate = (
        x509.CertificateBuilder()
        .subject_name(server_name)
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(hours=2))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.DNSName("host.docker.internal"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_path = directory / "acceptance-ca.pem"
    certificate_path = directory / "acceptance-server.pem"
    key_path = directory / "acceptance-server-key.pem"
    ca_path.write_bytes(ca_certificate.public_bytes(serialization.Encoding.PEM))
    certificate_path.write_bytes(server_certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        server_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca_path, certificate_path, key_path


def _wait_https(url: str, *, timeout_seconds: int) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with httpx.Client(verify=False, timeout=2, trust_env=False) as client:
                response = client.get(url)
            if response.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise AcceptanceFailure("acceptance HTTPS endpoint did not become ready")


def _compose_arguments(root: Path, environment_file: Path) -> list[str]:
    return [
        "docker",
        "compose",
        "--project-name",
        PROJECT_NAME,
        "--env-file",
        str(environment_file),
        "--file",
        str(root / "compose.production.yaml"),
        "--file",
        str(root / "compose.production.acceptance.yaml"),
    ]


def _start_fixture(
    root: Path,
    service: str,
    certificate: Path,
    key: Path,
    port: int,
    environment: Mapping[str, str],
) -> subprocess.Popen[str]:
    return subprocess.Popen(
        (
            sys.executable,
            str(root / "scripts" / "production_acceptance_fixture.py"),
            service,
            "--certificate",
            str(certificate),
            "--private-key",
            str(key),
            "--port",
            str(port),
        ),
        cwd=root,
        env=dict(environment),
        text=True,
    )


def _stop_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _seed_identity(compose: Sequence[str], root: Path) -> None:
    sql = """
INSERT INTO tenants (id, display_name, active, created_at)
VALUES ('tenant-acceptance', 'Production acceptance', true, now());
INSERT INTO identity_users (id, active, created_at)
VALUES ('viewer-acceptance', true, now());
INSERT INTO federated_identities (issuer, subject, actor_id, created_at)
VALUES (
  'https://host.docker.internal:3944',
  'viewer-acceptance',
  'viewer-acceptance',
  now()
);
INSERT INTO tenant_memberships (
  actor_id, tenant_id, roles, active, version, created_at, updated_at
)
VALUES (
  'viewer-acceptance', 'tenant-acceptance', '["VIEWER"]'::jsonb,
  true, 1, now(), now()
);
"""
    _run(
        (
            *compose,
            "exec",
            "--no-TTY",
            "postgres",
            "psql",
            "--username",
            "agentops_owner",
            "--dbname",
            "agentops",
            "--set",
            "ON_ERROR_STOP=1",
            "--command",
            sql,
        ),
        cwd=root,
        timeout_seconds=30,
    )


def _write_environment(directory: Path, ca_path: Path) -> tuple[Path, dict[str, str]]:
    owner_password = secrets.token_hex(24)
    runtime_password = secrets.token_hex(24)
    oidc_secret = secrets.token_hex(24)
    grafana_password = secrets.token_hex(24)
    secret_values = {
        "postgres-owner-password.txt": owner_password,
        "postgres-runtime-password.txt": runtime_password,
        "database-owner-url.txt": (
            f"postgresql+asyncpg://agentops_owner:{owner_password}@postgres:5432/agentops"
        ),
        "database-runtime-url.txt": (
            f"postgresql+asyncpg://agentops_runtime:{runtime_password}@postgres:5432/agentops"
        ),
        "oidc-client-secret.txt": oidc_secret,
        "artifact-keys.json": json.dumps(
            {"write_key": "acceptance", "keys": {"acceptance": secrets.token_hex(32)}}
        ),
        "grafana-admin-password.txt": grafana_password,
    }
    for filename, value in secret_values.items():
        _write_secret(directory / filename, value)
    values = {
        "AGENTOPS_PRODUCTION_PROJECT_NAME": PROJECT_NAME,
        "AGENTOPS_BIND_ADDRESS": "127.0.0.1",
        "AGENTOPS_CONSOLE_PORT": str(CONSOLE_HTTP_PORT),
        "GRAFANA_PORT": str(GRAFANA_PORT),
        "AGENTOPS_CONTROL_PLANE_IMAGE": "agentops-control-plane:production-acceptance",
        "AGENTOPS_CONSOLE_IMAGE": "agentops-console:production-acceptance",
        "AGENTOPS_RELEASE_VERSION": "production-acceptance",
        "AGENTOPS_DATABASE_NAME": "agentops",
        "AGENTOPS_DATABASE_OWNER_USER": "agentops_owner",
        "AGENTOPS_POSTGRES_OWNER_PASSWORD_FILE": str(
            (directory / "postgres-owner-password.txt").resolve()
        ),
        "AGENTOPS_POSTGRES_RUNTIME_PASSWORD_FILE": str(
            (directory / "postgres-runtime-password.txt").resolve()
        ),
        "AGENTOPS_DATABASE_OWNER_URL_FILE": str((directory / "database-owner-url.txt").resolve()),
        "AGENTOPS_DATABASE_RUNTIME_URL_FILE": str(
            (directory / "database-runtime-url.txt").resolve()
        ),
        "AGENTOPS_OIDC_ISSUER": f"https://host.docker.internal:{OIDC_HTTPS_PORT}",
        "AGENTOPS_OIDC_AUDIENCE": "agentops-production-acceptance",
        "AGENTOPS_OIDC_AUTHORIZATION_ENDPOINT": f"https://localhost:{OIDC_HTTPS_PORT}/authorize",
        "AGENTOPS_OIDC_TOKEN_ENDPOINT": f"https://host.docker.internal:{OIDC_HTTPS_PORT}/token",
        "AGENTOPS_OIDC_JWKS_URL": f"https://host.docker.internal:{OIDC_HTTPS_PORT}/jwks",
        "AGENTOPS_OIDC_CLIENT_ID": "agentops-console-acceptance",
        "AGENTOPS_OIDC_CLIENT_SECRET_FILE": str((directory / "oidc-client-secret.txt").resolve()),
        "AGENTOPS_ARTIFACT_KEYS_FILE": str((directory / "artifact-keys.json").resolve()),
        "AGENTOPS_OIDC_REDIRECT_URI": f"https://localhost:{CONSOLE_HTTPS_PORT}/auth/callback",
        "AGENTOPS_WORKER_ID": "worker-production-acceptance-1",
        "GRAFANA_ADMIN_USER": "agentops-admin",
        "GRAFANA_ADMIN_PASSWORD_FILE": str((directory / "grafana-admin-password.txt").resolve()),
        "AGENTOPS_ACCEPTANCE_CA_FILE": str(ca_path.resolve()),
    }
    environment_file = directory / "acceptance.env"
    environment_file.write_text(
        "".join(f"{name}={value.replace('\\', '/')}\n" for name, value in values.items()),
        encoding="utf-8",
    )
    fixture_environment = dict(os.environ)
    fixture_environment.update(
        {
            "AGENTOPS_ACCEPTANCE_OIDC_ISSUER": values["AGENTOPS_OIDC_ISSUER"],
            "AGENTOPS_ACCEPTANCE_OIDC_AUDIENCE": values["AGENTOPS_OIDC_AUDIENCE"],
            "AGENTOPS_ACCEPTANCE_OIDC_CLIENT_ID": values["AGENTOPS_OIDC_CLIENT_ID"],
            "AGENTOPS_ACCEPTANCE_OIDC_CLIENT_SECRET": oidc_secret,
            "AGENTOPS_ACCEPTANCE_OIDC_REDIRECT_URI": values["AGENTOPS_OIDC_REDIRECT_URI"],
            "AGENTOPS_ACCEPTANCE_OIDC_SUBJECT": "viewer-acceptance",
        }
    )
    return environment_file, fixture_environment


def _worker_sql(compose: Sequence[str], root: Path, statement: str) -> str:
    result = subprocess.run(
        (
            *compose,
            "exec",
            "--no-TTY",
            "postgres",
            "psql",
            "-qAt",
            "--username",
            "agentops_owner",
            "--dbname",
            "agentops",
            "--set",
            "ON_ERROR_STOP=1",
            "--command",
            statement,
        ),
        cwd=root,
        capture_output=True,
        text=True,
        timeout=40,
        check=False,
    )
    if result.returncode != 0:
        raise AcceptanceFailure("worker acceptance database check failed")
    return result.stdout.strip()


def _verify_worker_resume(compose: Sequence[str], root: Path) -> None:
    def sql(statement: str) -> str:
        return _worker_sql(compose, root, statement)

    def worker(mode: str, status: int) -> None:
        source = root / "scripts" / "production_worker_acceptance_fixture.py"
        target = "/tmp/production-worker-acceptance.py"
        result = subprocess.run(
            (
                *compose,
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "-v",
                f"{source.as_posix()}:{target}:ro",
                "-e",
                f"AGENTOPS_ACCEPTANCE_WORKER_MODE={mode}",
                "-e",
                f"AGENTOPS_WORKER_ID=acceptance-{mode}",
                "-e",
                "AGENTOPS_WORKER_LEASE_SECONDS=3",
                "worker",
                "python",
                target,
            ),
            cwd=root,
            capture_output=True,
            text=True,
            timeout=100,
            check=False,
        )
        if result.returncode != status:
            raise AcceptanceFailure(f"worker acceptance process failed in {mode} mode")

    sql("""
INSERT INTO incidents (id, tenant_id, severity, service, state, version, opened_at, updated_at)
VALUES ('incident-worker-acceptance', 'tenant-acceptance', 'SEV2', 'orders', 'INVESTIGATING',
    1, now(), now());
INSERT INTO jobs (id, tenant_id, incident_id, workflow_run_id, type, schema_version, payload_ref,
    correlation_id, causation_id, priority, status, created_at, available_at, max_attempts,
    attempt_count, failure_route)
VALUES ('job-worker-acceptance', 'tenant-acceptance', 'incident-worker-acceptance',
    'run-worker-acceptance', 'workflow.investigate', 'workflow/v1', 'incident-worker-acceptance',
    'correlation-worker-acceptance', 'cause-worker-acceptance', 50, 'PENDING', now(), now(),
    2, 0, 'NEEDS_HUMAN');
""")
    worker("crash", 75)
    state = "SELECT status, attempt_count FROM jobs WHERE id = 'job-worker-acceptance'"
    if sql(state) != "LEASED|1":
        raise AcceptanceFailure("crashed worker did not leave a recoverable lease")
    worker("resume", 0)
    if sql(state) != "COMPLETED|2":
        raise AcceptanceFailure("replacement worker did not complete the reclaimed lease")
    print("[production-acceptance] worker-resume crash=1 takeover=1 handoff=1 completed=1")


def _verify_enabled_worker(compose: Sequence[str], root: Path, directory: Path) -> None:
    prompt_fixture = root / "scripts" / "production_diagnosis_prompt_fixture.py"
    _run(
        (
            *compose,
            "run",
            "--rm",
            "--no-deps",
            "-T",
            "-v",
            f"{prompt_fixture.as_posix()}:/tmp/acceptance-prompt.py:ro",
            "-e",
            "AGENTOPS_WORKER_ID=acceptance-prompt-fixture",
            "worker",
            "python",
            "/tmp/acceptance-prompt.py",
        ),
        cwd=root,
        timeout_seconds=60,
    )
    _worker_sql(
        compose,
        root,
        """
INSERT INTO incidents (id, tenant_id, severity, service, state, version, opened_at, updated_at)
VALUES ('incident-enabled-worker-own', 'tenant-acceptance', 'SEV2', 'unapproved-service',
    'INVESTIGATING', 1, now(), now()),
       ('incident-enabled-worker-foreign', 'tenant-acceptance-foreign', 'SEV2', 'orders',
    'INVESTIGATING', 1, now(), now());
INSERT INTO jobs (id, tenant_id, incident_id, workflow_run_id, type, schema_version, payload_ref,
    correlation_id, causation_id, priority, status, created_at, available_at, max_attempts,
    attempt_count, failure_route)
VALUES ('job-enabled-worker-own', 'tenant-acceptance', 'incident-enabled-worker-own',
    'run-enabled-worker-own', 'workflow.investigate', 'workflow/v1', 'incident-enabled-worker-own',
    'correlation-enabled-worker-own', 'cause-enabled-worker-own', 50, 'PENDING', now(), now(),
    1, 0, 'NEEDS_HUMAN'),
       ('job-enabled-worker-foreign', 'tenant-acceptance-foreign',
    'incident-enabled-worker-foreign', 'run-enabled-worker-foreign',
    'workflow.investigate', 'workflow/v1',
    'incident-enabled-worker-foreign', 'correlation-enabled-worker-foreign',
    'cause-enabled-worker-foreign', 90, 'PENDING', now(), now(), 1, 0, 'NEEDS_HUMAN');
""",
    )
    settings = directory / "worker-diagnosis.json"
    _write_secret(
        settings,
        json.dumps(
            {
                "schema_version": "1.0.0",
                "environment": "production",
                "services": ["orders"],
                "prompt_id": "acceptance-diagnosis",
                "model_api_key": secrets.token_urlsafe(32),
                "rate_card_version": "1.0.0",
                "uncached_input_nanounits_per_million": 1,
                "cached_input_nanounits_per_million": 1,
                "output_nanounits_per_million": 1,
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
                "lineage_key_hex": secrets.token_hex(32),
                "prometheus": {"origin": "https://metrics.example.test"},
                "loki": {"origin": "https://logs.example.test", "organization": "acceptance"},
                "tempo": {"origin": "https://traces.example.test", "organization": "acceptance"},
            }
        ),
    )
    suffix = secrets.token_hex(6)
    network = f"{PROJECT_NAME}-closed-egress-{suffix}"
    container = f"{PROJECT_NAME}-enabled-worker-{suffix}"
    environment = {
        **os.environ,
        "AGENTOPS_WORKER_DIAGNOSIS_EGRESS_NETWORK": network,
        "AGENTOPS_WORKER_DIAGNOSIS_FILE": settings.as_posix(),
        "AGENTOPS_WORKER_INVESTIGATION_TENANT": "tenant-acceptance",
    }
    enabled = (*compose, "--file", str(root / "compose.production.diagnosis.yaml"))
    _run(("docker", "network", "create", "--internal", network), cwd=root, timeout_seconds=20)
    try:
        _run(
            (
                *enabled,
                "run",
                "--rm",
                "--detach",
                "--no-deps",
                "--name",
                container,
                "-e",
                "AGENTOPS_WORKER_ID=acceptance-enabled",
                "worker",
            ),
            cwd=root,
            environment=environment,
            timeout_seconds=45,
        )
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            state = _worker_sql(
                compose,
                root,
                """
SELECT status, attempt_count FROM jobs
WHERE id IN ('job-enabled-worker-own', 'job-enabled-worker-foreign') ORDER BY id;
""",
            )
            if state == "PENDING|0\nNEEDS_HUMAN|1":
                count = _worker_sql(
                    compose,
                    root,
                    """
SELECT count(*) FROM model_call_traces WHERE workflow_run_id IN
    ('run-enabled-worker-own', 'run-enabled-worker-foreign');
""",
                )
                if count != "0":
                    raise AcceptanceFailure("enabled Worker dispatched an unauthorized model call")
                print(
                    "[production-acceptance] enabled-worker "
                    "scoped=1 foreign-pending=1 model-calls=0"
                )
                break
            time.sleep(2)
        else:
            raise AcceptanceFailure("enabled Worker did not prove its lease boundary")
    finally:
        subprocess.run(
            ("docker", "stop", "--time", "15", container),
            cwd=root,
            capture_output=True,
            check=False,
            timeout=30,
        )
        _run(("docker", "network", "rm", network), cwd=root, timeout_seconds=30)


def run_acceptance(
    *, skip_build: bool = False, worker_resume: bool = False, enabled_worker: bool = False
) -> None:
    """Build, exercise, and always remove one exact disposable acceptance project."""
    root = repository_root()
    directory = (root / ".docker-config" / "production-acceptance").resolve()
    expected_parent = (root / ".docker-config").resolve()
    if directory.parent != expected_parent:
        raise AcceptanceFailure("acceptance workspace escaped the repository-local runtime path")
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    ca_path, certificate_path, key_path = _generate_ephemeral_tls(directory)
    environment_file, fixture_environment = _write_environment(directory, ca_path)
    compose = _compose_arguments(root, environment_file)
    processes: list[subprocess.Popen[str]] = []
    try:
        print("[production-acceptance] stage=clean")
        _run((*compose, "down", "--volumes", "--remove-orphans"), cwd=root, timeout_seconds=60)
        if not skip_build:
            print("[production-acceptance] stage=build-control-plane")
            _run(
                (
                    "docker",
                    "build",
                    "--file",
                    "Dockerfile.control-plane",
                    "--tag",
                    "agentops-control-plane:production-acceptance",
                    ".",
                ),
                cwd=root,
                timeout_seconds=600,
            )
            print("[production-acceptance] stage=build-console")
            _run(
                (
                    "docker",
                    "build",
                    "--file",
                    "console/Dockerfile",
                    "--tag",
                    "agentops-console:production-acceptance",
                    "console",
                ),
                cwd=root,
                timeout_seconds=600,
            )
        print("[production-acceptance] stage=start-oidc")
        processes.append(
            _start_fixture(
                root,
                "oidc",
                certificate_path,
                key_path,
                OIDC_HTTPS_PORT,
                fixture_environment,
            )
        )
        _wait_https(f"https://localhost:{OIDC_HTTPS_PORT}/healthz", timeout_seconds=30)
        print("[production-acceptance] stage=start-compose")
        _run(
            (*compose, "up", "--detach", "--wait", "--wait-timeout", "180"),
            cwd=root,
            timeout_seconds=240,
        )
        print("[production-acceptance] stage=seed-identity")
        _seed_identity(compose, root)
        print("[production-acceptance] stage=start-tls-proxy")
        processes.append(
            _start_fixture(
                root,
                "proxy",
                certificate_path,
                key_path,
                CONSOLE_HTTPS_PORT,
                fixture_environment,
            )
        )
        _wait_https(f"https://localhost:{CONSOLE_HTTPS_PORT}/sign-in", timeout_seconds=30)
        print("[production-acceptance] stage=browser")
        browser_environment = dict(os.environ)
        browser_environment["AGENTOPS_ACCEPTANCE_BASE_URL"] = (
            f"https://localhost:{CONSOLE_HTTPS_PORT}"
        )
        browser_environment["AGENTOPS_ACCEPTANCE_OUTPUT_DIR"] = str(directory / "playwright-output")
        _run(
            (
                "npm.cmd" if os.name == "nt" else "npm",
                "exec",
                "--",
                "playwright",
                "test",
                "tests/production-acceptance.spec.ts",
                "--config=playwright.production.config.ts",
            ),
            cwd=root / "console",
            environment=browser_environment,
            timeout_seconds=180,
        )
        print("[production-acceptance] passed oidc=1 session=1 allowed=1 forbidden=1 logout=1")
        if worker_resume:
            _verify_worker_resume(compose, root)
        if enabled_worker:
            print("[production-acceptance] stage=enabled-worker")
            _verify_enabled_worker(compose, root, directory)
    finally:
        print("[production-acceptance] stage=cleanup")
        for process in reversed(processes):
            _stop_process(process)
        try:
            _run(
                (*compose, "down", "--volumes", "--remove-orphans", "--timeout", "20"),
                cwd=root,
                timeout_seconds=90,
            )
        except (AcceptanceFailure, subprocess.TimeoutExpired):
            print("[production-acceptance] cleanup failed", file=sys.stderr)
        if directory.exists() and directory.parent == expected_parent:
            shutil.rmtree(directory)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--worker-resume", action="store_true")
    parser.add_argument("--enabled-worker", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI wrapper with content-free failure output."""
    arguments = _parser().parse_args(argv)
    try:
        run_acceptance(
            skip_build=arguments.skip_build,
            worker_resume=arguments.worker_resume,
            enabled_worker=arguments.enabled_worker,
        )
    except (AcceptanceFailure, OSError, subprocess.TimeoutExpired, ValueError):
        print("[production-acceptance] failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
