"""Offline fault injection after archive verification. Never persist substituted evidence."""

import argparse
import asyncio
import hashlib
import json
from contextlib import ExitStack
from copy import copy, deepcopy
from pathlib import Path
from unittest.mock import patch

from scripts import database_checkout, early_checkout, linked_payment, six_checkout
from scripts.database_checkout import PLAN
from scripts.six_checkout import Row, review
from scripts.verify_common_checkout import restore, verified_rows

OUTPUT = six_checkout.OUTPUT.with_name("six-checkout-controls.json")


def contradict(data: list[list[Row]], i: int) -> list[list[Row]]:
    altered = deepcopy(data)
    rows = altered[i]
    if i in (0, 1):
        rows[0]["pid"] += 1
    elif i in (2, 8):
        operation = "reserve_inventory" if i == 2 else "save_order"
        active = any(
            m["operation"] == operation and m["result"] == "error" and m["increase"] > 0
            for m in rows
        )
        rows.append(
            dict(
                operation=operation,
                dependency="redis" if i == 2 else "postgres",
                increase=1,
                result="ok" if active else "error",
            )
        )
    elif i == 3:
        rows.append(
            dict(
                operation="reserve_inventory",
                dependency="redis",
                event_ns=data[-1][0]["order_start"],
                result="error",
            )
        )
    elif i in (4, 5, 6, 7):
        if rows:
            target = next(r for r in rows if r["route"] != "/readyz")
            target["status"] = "500" if target["status"] != "500" else "503"
        else:
            trace = data[-1][0]
            extra: Row = dict(route="/v1/orders" if i < 6 else "/v1/authorizations", status="503")
            if i % 2:
                extra.update(
                    trace_id=trace["trace_id"],
                    span_id=trace["order_span"],
                    event_ns=trace["order_start"],
                )
            else:
                extra.update(evaluated_ns=trace["order_end"])
            rows.append(extra)
    elif i == 9:
        rows.append(dict(kind="ready", trace_id=data[-1][0]["trace_id"], result="error"))
    elif i == 10:
        http = rows[0]["http"]
        http["order"] = 500 if http["order"] != 500 else 200
    else:
        raise ValueError("unknown read")
    return altered


def refusal(decision: Row) -> str:
    if (
        decision["disposition"] != "HUMAN_HANDOFF"
        or decision["gate"] is not None
        or not decision["reason"]
    ):
        raise ValueError("control did not stop before gate")
    return str(decision["reason"])


async def replay(base: Path) -> Row:
    raw = six_checkout.OUTPUT.read_bytes()
    if await six_checkout.replay(base) != json.loads(raw):
        raise ValueError("original decisions changed")
    windows = {}
    for name in json.loads(raw)["windows"]:
        store = restore(base / name, count=len(PLAN))
        original = verified_rows(store, PLAN)
        if any(m["route"] == "/readyz" for m in original[4]):
            unrelated = deepcopy(original)
            next(m for m in unrelated[4] if m["route"] == "/readyz")["status"] = "500"
            with (
                patch.object(six_checkout, "verified_rows", return_value=unrelated),
                patch.object(database_checkout, "verified_rows", return_value=unrelated),
            ):
                if await review(store) != json.loads(raw)["windows"][name]["decision"]:
                    raise ValueError("unrelated readiness status changed diagnosis")
        missing = []
        conflicts = []
        for i, key in enumerate(store.records):
            partial = copy(store)
            partial.records = store.records.copy()
            del partial.records[key]
            missing.append(refusal(await review(partial)))
            changed = contradict(original, i)
            # All branch validators see the same synthetic projection, including
            # the nine-read view used after the database checks.
            with ExitStack() as stack:
                for module in (six_checkout, database_checkout, early_checkout, linked_payment):
                    projection = (
                        changed
                        if module in (six_checkout, database_checkout)
                        else [*changed[:8], changed[-1]]
                    )
                    stack.enter_context(
                        patch.object(module, "verified_rows", return_value=projection)
                    )
                decision = await review(store)
            if decision["gate"] is not None:
                raise ValueError(f"unexpected gate for {name} index {i}")
            conflicts.append(refusal(decision))
        if original != verified_rows(store, PLAN):
            raise ValueError("capture drift")
        windows[name] = dict(missing=missing, contradictory=conflicts)
    return dict(
        schema_version="six-checkout-controls/1.0.0",
        source_sha256=hashlib.sha256(raw).hexdigest(),
        plan=[list(read) for read in PLAN],
        windows=windows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    encoded = (
        json.dumps(asyncio.run(replay(parser.parse_args().base)), sort_keys=True, indent=2) + "\n"
    ).encode()
    if OUTPUT.exists():
        if OUTPUT.read_bytes() != encoded:
            raise ValueError("control drift")
        print("Verified six checkout controls")
    else:
        with OUTPUT.open("xb") as out:
            out.write(encoded)
