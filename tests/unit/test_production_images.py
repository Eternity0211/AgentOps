"""Static supply-chain and privilege contracts for production application images."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYTHON_BASE = (
    "python:3.12.14-slim@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f"
)
NODE_BASE = (
    "node:22.17.0-bookworm-slim@sha256:"
    "b04ce4ae4e95b522112c2e5c52f781471a5cbc3b594527bcddedee9bc48c03a0"
)


def _lines(path: str) -> tuple[str, ...]:
    return tuple(
        line.strip()
        for line in (ROOT / path).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


def test_control_plane_image_is_pinned_non_root_and_contains_both_process_entries() -> None:
    lines = _lines("Dockerfile.control-plane")

    assert lines[0] == f"FROM {PYTHON_BASE} AS builder"
    assert f"FROM {PYTHON_BASE}" in lines
    assert "RUN pip install --no-cache-dir uv==0.13.4 \\" in lines
    assert "&& uv sync --frozen --no-dev --no-editable \\" in lines
    assert "openssl=3.5.7-1~deb13u3 \\" in lines
    assert "libpcre2-8-0=10.46-1~deb13u3 \\" in lines
    assert "libpq5=17.12-0+deb13u1 \\" in lines
    assert "USER 10001:10001" in lines
    assert 'CMD ["agentops-api"]' in lines
    assert any("alembic.ini" in line for line in lines)
    assert any("migrations" in line for line in lines)
    assert all("COPY ." not in line for line in lines)

    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'agentops-api = "agentops_incident_commander.apps.api:main"' in project
    database_ready_entry = (
        "agentops-database-ready = "
        '"agentops_incident_commander.apps.database_runtime:readiness_main"'
    )
    assert database_ready_entry in project
    assert (
        'agentops-migrate = "agentops_incident_commander.apps.database_runtime:migrate_main"'
        in project
    )
    assert 'agentops-worker = "agentops_incident_commander.apps.worker:main"' in project


def test_console_image_is_pinned_standalone_non_root_and_server_only_configured() -> None:
    lines = _lines("console/Dockerfile")

    assert lines[0] == f"FROM {NODE_BASE} AS dependencies"
    assert f"FROM {NODE_BASE} AS runner" in lines
    assert "RUN npm ci --ignore-scripts" in lines
    assert "ARG AGENTOPS_INTERNAL_API_URL=http://api:8000" in lines
    assert any("/app/.next/standalone" in line for line in lines)
    assert "USER node:node" in lines
    assert 'CMD ["node", "server.js"]' in lines
    assert all("npm run dev" not in line for line in lines)

    next_config = (ROOT / "console/next.config.ts").read_text(encoding="utf-8")
    assert 'output: "standalone"' in next_config


def test_docker_contexts_exclude_local_secrets_dependencies_and_test_outputs() -> None:
    root_ignores = set(_lines(".dockerignore"))
    console_ignores = set(_lines("console/.dockerignore"))

    assert {".git", ".venv", "**/node_modules", "secrets", ".env", "*.pem"} <= root_ignores
    assert {
        "node_modules",
        ".next",
        ".env",
        "tests",
        ".mypy_cache",
        "**/*.test.tsx",
    } <= console_ignores
