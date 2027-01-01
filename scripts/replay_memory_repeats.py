"""Offline paired development comparison. No dropped attempts or winner selection."""

import hashlib
import json
import re
from pathlib import Path
from statistics import median
from typing import Any

from scripts import aligned_memory as aligned
from scripts.capture_memory_repeats import PLAN, ROOT, digest
from scripts.verify_common_checkout import restore, verified_rows

OUTPUT = PLAN.with_name("memory-repeats.json")
PRIOR = Path("artifacts/common-checkout/f7f9309b25f34a7bb8f0f6d1734b2480")
Row = dict[str, Any]


def register(base: Path, seen: set[str]) -> None:
    for name in ("baseline", "memory-leak"):
        store = restore(base / name, count=15)
        data = verified_rows(store, aligned.PLAN)
        ids = {
            store.incident.value,
            store.workflow.value,
            *(k.value for k in store.records),
            *(t["trace_id"] for t in data[-1]),
        }
        if len(ids) != 23 or seen.intersection(ids):
            raise ValueError("repeated capture identity")
        seen.update(ids)


def cost(row: Row) -> int:
    starts, ends = row["probe_start_lag_ns"], row["probe_end_lag_ns"]
    if (
        len(starts) != 6
        or len(ends) != 6
        or any(not 0 <= a <= b for a, b in zip(starts, ends, strict=True))
    ):
        raise ValueError("invalid probe intervals")
    return sum(ends) - sum(starts)


def summarize(rounds: list[Row]) -> Row:
    if len(rounds) != 3 or [r["round"] for r in rounds] != [1, 2, 3]:
        raise ValueError("incomplete schedule")
    totals = {}
    times = []
    for name in ("baseline", "memory-leak"):
        pairs = {"both": 0, "outer_only": 0, "aligned_only": 0, "neither": 0}
        for r in rounds:
            window = r["windows"][name]
            choices = (window["outer_choice"], window["choice"])
            if not set(choices) <= {"handoff", "continuous-retention"}:
                raise ValueError("invalid selection")
            a, b = (c == "continuous-retention" for c in choices)
            pairs[
                {
                    (True, True): "both",
                    (True, False): "outer_only",
                    (False, True): "aligned_only",
                    (False, False): "neither",
                }[a, b]
            ] += 1
            times.append(cost(window))
        totals[name] = pairs
    return dict(
        paired_retention=totals,
        allocator_retention={
            k: sum(r["controls"][k]["choice"] == "continuous-retention" for r in rounds)
            for k in ("growth", "release", "rebound")
        },
        extra_reads=6 * len(times),
        probe_ns=dict(min=min(times), median=median(times), max=max(times), total=sum(times)),
    )


def replay() -> Row:
    plan = json.loads(PLAN.read_bytes())
    if (ROOT / "plan.sha256").read_text(encoding="ascii") != digest():
        raise ValueError("plan drift")
    prior = json.loads(aligned.OUTPUT.read_bytes())
    if aligned.report(PRIOR, prior["archive"]) != prior:
        raise ValueError("pilot drift")
    seen: set[str] = set()
    register(PRIOR, seen)
    rounds = []
    previous_end = 0
    for i in range(1, plan["rounds"] + 1):
        target = ROOT / str(i)
        if (target / "exit").read_text(encoding="ascii") != "0":
            raise ValueError("failed simulator attempt")
        log = (target / "capture.log").read_bytes()
        folder = re.fullmatch(
            rb".*[\\/]artifacts[\\/]common-checkout[\\/]([0-9a-f]{32})", log.splitlines()[0]
        )
        if folder is None or b"order restored" not in log or b"1 passed" not in log:
            raise ValueError("incomplete simulator log")
        base = PRIOR.parent / folder[1].decode()
        register(base, seen)
        raw = (target / "controls.json").read_bytes()
        archive = json.loads(raw)
        if archive["image"] != prior["archive"]["image"]:
            raise ValueError("simulator image drift")
        for name in plan["controls"]:
            series = archive["cases"][name]
            if series[0]["start"] <= previous_end:
                raise ValueError("reused or reordered allocator series")
            previous_end = series[-1]["sample_end"]
        report = aligned.report(base, archive)
        rounds.append(
            dict(
                round=i,
                capture_sha256=hashlib.sha256(log).hexdigest(),
                controls_sha256=hashlib.sha256(raw).hexdigest(),
                controls=report["controls"],
                windows=report["windows"],
            )
        )
    return dict(
        schema_version=plan["version"],
        plan_sha256=digest(),
        rounds=rounds,
        summary=summarize(rounds),
    )


if __name__ == "__main__":
    data = replay()
    encoded = (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("repeat replay drift")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
    print(json.dumps(data["summary"]))
