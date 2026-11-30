"""Fail-closed validation for repository supply-chain and container controls."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

IMAGE_DIGEST = re.compile(r"^[^@\s]+:[^@\s]+@sha256:[0-9a-f]{64}$")
ACTION_SHA = re.compile(r"^[0-9a-f]{40}$")
NUMERIC_USER = re.compile(r"^USER\s+[1-9][0-9]*:[1-9][0-9]*\s*$", re.MULTILINE)
ACTION_USE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)", re.MULTILINE)
TRIVY_ACTION = "aquasecurity/trivy-action@"
TRIVY_VERSION = "v0.76.1"
LOCK_FILES = (
    "uv.lock",
    "console/package-lock.json",
)
DOCKERFILES = (
    "Dockerfile.simulator",
    "Dockerfile.evaluator",
    "Dockerfile.control-plane",
    "console/Dockerfile",
)
COMPOSE_FILES = (
    "compose.yaml",
    "compose.evaluation.yaml",
)


def repository_root() -> Path:
    """Return the repository root for the source checkout."""
    return Path(__file__).resolve().parents[2]


def _load_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        return error


def _validate_compose(path: Path) -> list[str]:
    violations: list[str] = []
    document = _load_yaml(path)
    if isinstance(document, Exception):
        return [f"{path.name} must be readable valid YAML"]
    if not isinstance(document, Mapping) or not isinstance(document.get("services"), Mapping):
        return [f"{path.name} services must be an object"]

    for name, service in sorted(document["services"].items()):
        if not isinstance(service, Mapping):
            violations.append(f"{path.name} service {name} must be an object")
            continue
        image = service.get("image")
        is_built = "build" in service
        if not isinstance(image, str):
            violations.append(f"{path.name} service {name} must declare an image")
        elif is_built:
            if "@" in image or ":" not in image or image.endswith(":latest"):
                violations.append(
                    f"{path.name} built service {name} must use an explicit local image tag"
                )
        elif IMAGE_DIGEST.fullmatch(image) is None:
            violations.append(f"{path.name} external service {name} must pin tag and sha256 digest")
        if is_built and service.get("cap_drop") != ["ALL"]:
            violations.append(f"{path.name} built service {name} must drop all capabilities")
        if service.get("privileged") is True:
            violations.append(f"{path.name} service {name} must not be privileged")
        if service.get("read_only") is not True:
            violations.append(f"{path.name} service {name} must use a read-only root filesystem")
        if "no-new-privileges:true" not in service.get("security_opt", []):
            violations.append(f"{path.name} service {name} must disable privilege escalation")
        if "/var/run/docker.sock" in json.dumps(service.get("volumes", []), sort_keys=True):
            violations.append(f"{path.name} service {name} must not mount the Docker socket")
    return violations


def _validate_dockerfile(path: Path) -> list[str]:
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return [f"{path.name} must be readable"]
    violations: list[str] = []
    from_lines = [line.strip() for line in content.splitlines() if line.startswith("FROM ")]
    stages: set[str] = set()
    invalid_base = not from_lines
    for line in from_lines:
        parts = line.removeprefix("FROM ").split()
        source = parts[0]
        if source not in stages and IMAGE_DIGEST.fullmatch(source) is None:
            invalid_base = True
        if len(parts) == 3 and parts[1].upper() == "AS":
            stages.add(parts[2])
        elif len(parts) != 1:
            invalid_base = True
    if invalid_base:
        violations.append(f"{path.name} must pin every tagged base image by sha256 digest")
    user_lines = [line.strip() for line in content.splitlines() if line.startswith("USER ")]
    named_node_user = path.as_posix().endswith("console/Dockerfile") and user_lines == [
        "USER node:node"
    ]
    if len(user_lines) != 1 or (
        NUMERIC_USER.fullmatch(user_lines[0]) is None and not named_node_user
    ):
        violations.append(f"{path.name} must declare one approved non-root user")
    if not path.as_posix().endswith("console/Dockerfile") and (
        "openssl=" not in content or "libpcre2-8-0=" not in content
    ):
        violations.append(f"{path.name} must install reviewed fixed OS security packages")
    return violations


def _validate_workflows(root: Path) -> list[str]:
    violations: list[str] = []
    workflow_files = sorted((root / ".github" / "workflows").glob("*.yml"))
    if not workflow_files:
        return ["repository must contain GitHub Actions workflows"]
    for path in workflow_files:
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            violations.append(f"workflow {path.name} must be readable")
            continue
        for use in ACTION_USE.findall(content):
            if use.startswith("./"):
                continue
            _, separator, revision = use.rpartition("@")
            if not separator or ACTION_SHA.fullmatch(revision) is None:
                violations.append(f"workflow {path.name} action {use} must pin a full commit SHA")
        document = yaml.safe_load(content)
        if not isinstance(document, Mapping):
            continue
        jobs = document.get("jobs")
        if not isinstance(jobs, Mapping):
            continue
        for job in jobs.values():
            if not isinstance(job, Mapping):
                continue
            steps = job.get("steps", ())
            if not isinstance(steps, Sequence) or isinstance(steps, str):
                continue
            for step in steps:
                if not isinstance(step, Mapping):
                    continue
                use = step.get("uses")
                if not isinstance(use, str) or not use.startswith(TRIVY_ACTION):
                    continue
                inputs = step.get("with")
                if not isinstance(inputs, Mapping) or inputs.get("version") != TRIVY_VERSION:
                    violations.append(
                        f"workflow {path.name} Trivy steps must pin binary {TRIVY_VERSION}"
                    )
    return violations


def _validate_lockfiles(root: Path) -> list[str]:
    violations = [
        f"lock file {name} must be committed" for name in LOCK_FILES if not (root / name).is_file()
    ]
    package_json = root / "console" / "package.json"
    package_lock = root / "console" / "package-lock.json"
    if package_json.is_file() and package_lock.is_file():
        try:
            manifest = json.loads(package_json.read_text(encoding="utf-8"))
            lock = json.loads(package_lock.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            violations.append("console package manifest and lock must be readable valid JSON")
        else:
            if lock.get("lockfileVersion") != 3 or not isinstance(lock.get("packages"), Mapping):
                violations.append("console package-lock.json must use lockfileVersion 3")
            for group in ("dependencies", "devDependencies"):
                dependencies = manifest.get(group, {})
                if not isinstance(dependencies, Mapping):
                    violations.append(f"console package.json {group} must be an object")
                    continue
                for name, version in dependencies.items():
                    if (
                        not isinstance(version, str)
                        or re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) is None
                    ):
                        violations.append(f"console dependency {name} must use an exact version")
    return violations


def validate_repository(root: Path) -> tuple[str, ...]:
    """Return deterministic supply-chain violations for a source checkout."""
    violations = _validate_lockfiles(root)
    for name in COMPOSE_FILES:
        violations.extend(_validate_compose(root / name))
    for name in DOCKERFILES:
        violations.extend(_validate_dockerfile(root / name))
    violations.extend(_validate_workflows(root))
    return tuple(violations)


def main(argv: Sequence[str] | None = None) -> int:
    """Validate the repository supply-chain contract."""
    if argv:
        print(
            "[supply-chain] configuration-error reason=arguments are not supported", file=sys.stderr
        )
        return 2
    violations = validate_repository(repository_root())
    if violations:
        for violation in violations:
            print(f"[supply-chain] violation={violation}", file=sys.stderr)
        print(f"[supply-chain] failed violations={len(violations)}", file=sys.stderr)
        return 1
    print(
        f"[supply-chain] passed locks={len(LOCK_FILES)} dockerfiles={len(DOCKERFILES)} "
        f"compose_files={len(COMPOSE_FILES)}"
    )
    return 0
