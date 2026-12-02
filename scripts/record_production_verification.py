"""Create or validate a versioned record from sanitized browser acceptance output."""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

_PASS = "[production-acceptance] passed oidc=1 session=1 allowed=1 forbidden=1 logout=1"
_STAGES = (
    "clean",
    "build-control-plane",
    "build-console",
    "start-oidc",
    "start-compose",
    "seed-identity",
    "start-tls-proxy",
    "browser",
    "cleanup",
)
_VERSION_KEYS = {"docker", "compose", "python", "uv", "node", "npm", "playwright", "chromium", "os"}


def summarize(raw: bytes, versions: bytes, revision: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("expected a full Git commit SHA")
    lines = raw.decode("utf-8").splitlines()
    stages = [
        line.removeprefix("[production-acceptance] stage=")
        for line in lines
        if line.startswith("[production-acceptance] stage=")
    ]
    browser = [line for line in lines if re.fullmatch(r"  1 passed \([0-9.]+s\)", line)]
    allowed = {revision, _PASS, "cleanup_verified=1", *browser}
    allowed.update(f"[production-acceptance] stage={stage}" for stage in _STAGES)
    if (
        not lines
        or lines[0] != revision
        or tuple(stages) != _STAGES
        or len(browser) != 1
        or lines.count(_PASS) != 1
        or lines[-2:] != ["[production-acceptance] stage=cleanup", "cleanup_verified=1"]
        or len(lines) != len(_STAGES) + 4
        or any(line not in allowed for line in lines)
    ):
        raise ValueError("expected a full successful sanitized acceptance run and cleanup check")
    environment = json.loads(versions)
    if (
        not isinstance(environment, dict)
        or environment.keys() != _VERSION_KEYS
        or any(
            not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9 ._()/-]{1,100}", v)
            for v in environment.values()
        )
    ):
        raise ValueError("invalid acceptance runtime versions")
    return {
        "schema_version": 1,
        "tested_revision": revision,
        "acceptance_command": "uv run --frozen python scripts/run_production_acceptance.py",
        "acceptance_output_sha256": hashlib.sha256(raw).hexdigest(),
        "versions_sha256": hashlib.sha256(versions).hexdigest(),
        "versions": environment,
        "result": {
            "browser_cases": 1,
            "oidc": 1,
            "session": 1,
            "allowed": 1,
            "forbidden": 1,
            "logout": 1,
            "cleanup_verified": True,
        },
    }


def _git(checkout: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(checkout), *args], text=True, timeout=15
    ).strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--checkout", type=Path, default=Path.cwd())
    parser.add_argument("revision")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    summary_path = args.directory / "summary.json"
    if args.write and (
        _git(args.checkout, "rev-parse", "HEAD") != args.revision
        or _git(args.checkout, "status", "--porcelain")
    ):
        parser.error("writing requires a clean checkout at the tested revision")
    expected = summarize(
        (args.directory / "acceptance.txt").read_bytes(),
        (args.directory / "versions.json").read_bytes(),
        args.revision,
    )
    if _git(args.checkout, "cat-file", "-t", args.revision) != "commit":
        parser.error("tested revision must resolve to a commit")
    if args.write:
        with summary_path.open("x", encoding="utf-8", newline="\n") as output:
            output.write(json.dumps(expected, indent=2, sort_keys=True) + "\n")
    elif json.loads(summary_path.read_bytes()) != expected:
        parser.error("verification summary differs from the sanitized inputs")


if __name__ == "__main__":
    main()
