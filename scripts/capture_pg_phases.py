"""Collect local development traces from Tempo and retain them outside runtime evidence."""

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import httpx

from scripts.pg_phase_probe import CASES

BASE = Path("artifacts/pg-phase/v1")
PROBE = Path("scripts/pg_phase_probe.py")
SOURCE = Path("src/agentops_incident_commander/simulator/dependencies.py")


def digest(file: Path) -> str:
    return hashlib.sha256(file.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def docker(*args: str, source: bytes | None = None) -> str:
    return (
        subprocess.run(
            ["docker", *args],
            input=source,
            capture_output=True,
            check=True,
            timeout=120 if source else 15,
        )
        .stdout.decode()
        .strip()
    )


def check_local() -> None:
    if (
        os.environ.get("DOCKER_HOST")
        or docker("context", "show") != "desktop-linux"
        or docker("compose", "port", "gateway", "8000") != "127.0.0.1:8080"
        or docker("compose", "port", "tempo", "3200") != "127.0.0.1:13200"
        or Path("data/runtime/fault-state.json").exists()
    ):
        raise ValueError("requires restored local simulator")
    prefix = ("compose", "exec", "-T", "order", "python")
    actual = docker(
        *prefix,
        "-c",
        "from pathlib import Path;import hashlib;"
        "from agentops_incident_commander.simulator import dependencies as d;"
        "print(hashlib.sha256(Path(d.__file__).read_bytes().replace(b'\\r\\n',b'\\n')).hexdigest())",
    )
    if actual != digest(SOURCE):
        raise ValueError("simulator source drift")


def capture() -> None:
    check_local()
    prefix = ("compose", "exec", "-T", "order", "python")
    actual = digest(SOURCE)
    BASE.mkdir(parents=True)
    ids = json.loads(docker(*prefix, "-", source=PROBE.read_bytes()))
    if (
        tuple(ids) != CASES
        or len(set(ids.values())) != len(CASES)
        or any(not re.fullmatch("[0-9a-f]{32}", v) for v in ids.values())
    ):
        raise ValueError("incomplete probe output")
    (BASE / "index.json").write_text(
        json.dumps(dict(ids=ids, probe=digest(PROBE), source=actual)), encoding="utf8"
    )
    fetch()


def fetch(base: Path = BASE) -> None:
    ids = json.loads((base / "index.json").read_bytes())["ids"]
    with httpx.Client(timeout=5, trust_env=False) as client:
        for name in CASES:
            key = ids[name]
            if not re.fullmatch("[0-9a-f]{32}", key):
                raise ValueError("invalid trace identity")
            target = base / (name + ".json")
            if target.exists():
                continue
            for _ in range(15):
                response = client.get("http://127.0.0.1:13200/api/traces/" + key)
                if response.status_code != 404:
                    response.raise_for_status()
                    with target.open("xb") as out:
                        out.write(response.content)
                    break
                time.sleep(2)
            else:
                raise ValueError("trace not exported")
