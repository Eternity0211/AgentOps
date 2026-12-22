"""Bound provider charges for the closed recall batch without guessing invoice matches."""

import argparse
import asyncio
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import httpx
from evaluation.recall_batch import GRAPH, SINGLE, collect
from evaluation.recall_protocol import DATA, RUN, verify
from evaluation.reconcile_billing import Call, Invoice, Key, Scope, Usage, checked
from evaluation.score_recall_batch import audit

PUBLIC = Path(__file__).resolve().parents[1] / "evaluation/recall_confirmation/aggregate-v2.json"
AGGREGATE = "00fb3c81e03c30216ec292efa1b7934f419533431f8eb4d9c39dcaa0c566e555"
PIN = PUBLIC.with_name("billing-v2.json")


COMPANION_PIN = PUBLIC.parents[1] / "recall_development/companion-billing.json"
COMPANION_RESULT = "ac811ffeb58a57208d519a1e4e7d986f843d3e715e2acf4ac4e1868577f4ae43"


async def companion_inventory() -> tuple[str, list[Call]]:
    from scripts.run_companion import BASE, MODES, batch
    from scripts.run_companion import verify as verify_companion

    summary = json.loads(
        checked(COMPANION_PIN.with_name("companion-result.json"), COMPANION_RESULT)
    )
    digest = verify_companion()
    if summary["protocol"] != digest:
        raise ValueError("unexpected development protocol")
    root = BASE / "run"
    with httpx.HTTPTransport(retries=0, trust_env=False) as transport:
        rows = await batch(BASE / "runtime", root, digest, "unused", transport, collect=True)
    return journal_inventory(root, rows, digest, summary, MODES)


def inventory() -> tuple[str, list[Call]]:
    summary = json.loads(checked(PUBLIC, AGGREGATE))
    protocol, pins = verify()
    if summary["protocol_hash"] != protocol:
        raise ValueError("unexpected recall protocol")
    rows = collect(DATA, RUN, pins["index"], protocol, kind="EXTERNAL")
    return journal_inventory(RUN, rows, protocol, summary, (SINGLE, GRAPH))


def journal_inventory(
    root: Path,
    rows: list[dict[str, Any]],
    protocol: str,
    summary: dict[str, Any],
    modes: tuple[str, str],
) -> tuple[str, list[Call]]:
    files = {}
    calls = []
    for row in rows:
        arm = row["mode"]
        if arm not in modes:
            continue
        audit(root, row)
        path = root / arm / row["instance_id"] / "events.jsonl"
        raw = path.read_bytes()
        files[path.relative_to(root).as_posix()] = hashlib.sha256(raw).hexdigest()
        for line in raw.splitlines():
            event = json.loads(line)
            if "call_number" not in event or event["status"] == "STARTED":
                continue
            usage = event["usage"]
            if event["status"] not in ("SUCCEEDED", "FAILED") or not usage:
                raise ValueError("missing terminal usage")
            tokens = Usage(
                request_hash=event["request_hash"],
                input_tokens=usage["prompt_tokens"],
                output_tokens=usage["completion_tokens"],
            )
            calls.append(Call(arm, tokens, event["status"] == "FAILED"))
    for arm in modes:
        subset = [c for c in calls if c.arm == arm]
        expected = summary["calls"][arm]
        if (
            len(subset),
            sum(c.failed for c in subset),
            sum(c.usage.input_tokens for c in subset),
            sum(c.usage.output_tokens for c in subset),
        ) != (
            expected["requests"],
            sum(expected["failed_calls"].values()),
            expected["known_input_tokens"],
            expected["known_output_tokens"],
        ):
            raise ValueError("published usage mismatch")
    digest = hashlib.sha256(
        json.dumps([protocol, files], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return digest, calls


def reconcile(
    digest: str,
    calls: list[Call],
    scope: Scope | None = None,
    invoice: Invoice | None = None,
    *,
    companion: bool = False,
) -> dict[str, Any]:
    modes = ("baseline", "companion") if companion else (SINGLE, GRAPH)
    left, right = modes
    if not calls or {c.arm for c in calls} != set(modes) or (invoice is None) != (scope is None):
        raise ValueError("missing arm or scope")
    keys = Counter(c.usage.key for c in calls)
    hashes = Counter(c.usage.request_hash for c in calls)
    amounts: dict[Key, list[int]] = defaultdict(list)
    if invoice is not None:
        if (
            not scope
            or scope.archive_sha256 != digest
            or invoice.scope != scope
            or scope.start >= scope.end
            or len({line.line_sha256 for line in invoice.lines}) != len(invoice.lines)
            or sum(line.amount_nanousd for line in invoice.lines) != invoice.total_nanousd
            or any(not scope.start <= line.charged_at < scope.end for line in invoice.lines)
        ):
            raise ValueError("invalid invoice")
        for line in invoice.lines:
            amounts[line.key].append(line.amount_nanousd)
    complete = {k for k, n in keys.items() if len(amounts.get(k, ())) == n}
    matched = sum(keys[k] for k in complete)
    subtotal = sum(sum(amounts[k]) for k in complete)
    full = invoice is not None and matched == len(calls) == len(invoice.lines)
    bounds: dict[str, tuple[int, int]] = {}
    arms = {}
    for arm in modes:
        subset = [c for c in calls if c.arm == arm]
        counts = Counter(c.usage.key for c in subset)
        low = high = 0
        for k, n in counts.items():
            if k in complete:
                values = sorted(amounts[k])
                low += sum(values[:n])
                high += sum(values[-n:])
        bounds[arm] = (low, high)
        arms[arm] = dict(
            requests=len(subset),
            failed=sum(c.failed for c in subset),
            shared_hash=sum(hashes[c.usage.request_hash] > 1 for c in subset),
            ambiguous_with_usage=sum(keys[c.usage.key] > 1 for c in subset),
            bounds_nanousd=[low, high] if full else None,
            provider_nanousd=low if full and low == high else None,
        )
    delta_key = "companion_minus_baseline_nanousd" if companion else "graph_minus_single_nanousd"
    delta = (
        [bounds[right][0] - bounds[left][1], bounds[right][1] - bounds[left][0]] if full else None
    )
    return dict(
        schema_version="companion-billing/1.0.0" if companion else "recall-billing/1.0.0",
        archive_sha256=digest,
        arms=arms,
        statement=None
        if not invoice
        else dict(
            source_sha256=invoice.source_sha256,
            **{delta_key: delta},
            covered_requests=matched,
            uncovered_requests=len(calls) - matched,
            unmatched_lines=len(invoice.lines) - matched,
            covered_nanousd=subtotal,
            unmatched_nanousd=invoice.total_nanousd - subtotal,
            total_nanousd=invoice.total_nanousd,
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", type=Path)
    parser.add_argument("--invoice", type=Path)
    parser.add_argument("--companion", action="store_true")
    args = parser.parse_args()
    try:
        digest, calls = asyncio.run(companion_inventory()) if args.companion else inventory()
        pin = COMPANION_PIN if args.companion else PIN
        if reconcile(digest, calls, companion=args.companion) != json.loads(pin.read_bytes()):
            raise ValueError("inventory drift")
        result = reconcile(
            digest,
            calls,
            Scope.model_validate_json(args.scope.read_bytes()) if args.scope else None,
            Invoice.model_validate_json(args.invoice.read_bytes()) if args.invoice else None,
            companion=args.companion,
        )
    except (OSError, ValueError, TypeError, KeyError):
        parser.error("recall billing inputs rejected")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
