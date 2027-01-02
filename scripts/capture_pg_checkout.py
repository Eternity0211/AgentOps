"""Run the isolated rollback-only simulator checkout and collect its Tempo traces."""

import json
import re
import subprocess
from pathlib import Path

from scripts.capture_pg_phases import PROBE, SOURCE, check_local, digest, docker, fetch
from scripts.pg_phase_probe import CASES

ROOT = Path("artifacts/pg-checkout/v2")
TRIAL = Path("scripts/pg_checkout_probe.py")


SAMPLER = Path("scripts/pg_pool_sampler.py")
SAMPLED = Path("artifacts/pg-checkout/sampled-v1")


def capture(*, sampled: bool = False) -> None:
    root = SAMPLED if sampled else ROOT
    sources = (PROBE, TRIAL, SAMPLER) if sampled else (PROBE, TRIAL)
    check_local()
    cid = docker("compose", "ps", "-q", "order")
    image = docker("inspect", "--format", "{{.Image}}", cid)
    if image != docker("image", "inspect", "--format", "{{.Id}}", "agentops-simulator:local"):
        raise ValueError("order image drift")
    mounts = [
        arg
        for p in sources
        for arg in ("-v", f"{p.resolve().as_posix()}:/probe/scripts/{p.name}:ro")
    ]
    command = [
        "docker",
        "compose",
        "run",
        "--rm",
        "--no-deps",
        "-T",
        "--entrypoint",
        "python",
        "-w",
        "/probe",
        *mounts,
        "order",
        "-m",
        "scripts.pg_pool_sampler" if sampled else "scripts.pg_checkout_probe",
    ]
    root.mkdir(parents=True)
    status = subprocess.run(command, capture_output=True, timeout=150)
    if status.returncode:
        (root / "failure.log").write_bytes(status.stderr)
        raise ValueError("checkout failed, see private capture directory")
    rows = json.loads(status.stdout)
    ids = {name: row["trace"] for name, row in rows.items()}
    if (
        tuple(ids) != CASES
        or len(set(ids.values())) != 4
        or any(not re.fullmatch("[a-f0-9]{32}", v) for v in ids.values())
    ):
        raise ValueError("invalid checkout identities")
    index = dict(
        ids=ids,
        absent={k: v["absent"] for k, v in rows.items()},
        status={k: v["status"] for k, v in rows.items()},
        image=image,
        hashes={p.name: digest(p) for p in (*sources, SOURCE)},
    )
    (root / "index.json").write_text(json.dumps(index), encoding="utf8")
    if sampled:
        for name in CASES:
            (root / (name + ".samples.json")).write_text(
                json.dumps(rows[name]["samples"]), encoding="utf8"
            )
    fetch(root)


if __name__ == "__main__":
    capture()
