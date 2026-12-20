"""FC8 offline request census and conservative, private invoice joins."""

import argparse
import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "evaluation/results"
ARCHIVES = {
    "confirmation-v2": (
        RESULTS / "confirmation-v2/run-001",
        "file-hashes.json",
        "b2591cd04f8f3ecae3f2d7fdd1e84d4b81db833f156ca776dff97eca9089206c",
        {"controlled-graph": 438, "single-agent": 322},
    ),
    "rcaeval-v2": (
        RESULTS / "rcaeval/v2/run-001",
        "../run-001.sha256.json",
        "0070f22cac83e679d40f4f041f3104cc7eb63c931998e100695739f9ef1abbed",
        {"baseline": 90, "candidate": 90},
    ),
}
Digest = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
Nonnegative = Annotated[int, Field(ge=0)]
Key = tuple[str, int, int]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Usage(Record):
    request_hash: Digest
    input_tokens: Nonnegative
    output_tokens: Nonnegative

    @property
    def key(self) -> Key:
        return self.request_hash, self.input_tokens, self.output_tokens


class Line(Usage):
    line_sha256: Digest
    charged_at: AwareDatetime
    amount_nanousd: Nonnegative


class Scope(Record):
    archive_sha256: Digest
    account_sha256: Digest
    start: AwareDatetime
    end: AwareDatetime
    provider: Literal["deepseek"]
    currency: Literal["USD"]


class Invoice(Record):
    schema_version: Literal["fc8-invoice/1.0.0"]
    scope: Scope
    source_sha256: Digest
    total_nanousd: Nonnegative
    lines: tuple[Line, ...] = Field(min_length=1)


@dataclass(frozen=True)
class Call:
    arm: str
    usage: Usage
    failed: bool


def checked(path: Path, digest: str) -> bytes:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("billing archive hash mismatch")
    return data


def census(name: str) -> list[Call]:
    root, manifest, digest, expected = ARCHIVES[name]
    files = json.loads(checked(root / manifest, digest))
    calls = []
    for filename, checksum in files.items():
        if not filename.endswith("/events.jsonl"):
            continue
        path = Path(filename)
        arm = path.parts[-3]
        events = [
            e
            for line in checked(root / path, checksum).splitlines()
            if "call_number" in (e := json.loads(line))
        ]
        for started, finished in zip(events[::2], events[1::2], strict=True):
            if (
                started["request_hash"] != finished["request_hash"]
                or started["call_number"] != finished["call_number"]
                or finished["status"] not in {"FAILED", "SUCCEEDED"}
            ):
                raise ValueError("invalid call sequence")
            usage = finished["usage"]
            if name == "confirmation-v2":
                if (
                    started["status"] != "STARTED"
                    or usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]
                ):
                    raise ValueError("invalid lab usage")
                tokens = Usage(
                    request_hash=finished["request_hash"],
                    input_tokens=usage["prompt_tokens"],
                    output_tokens=usage["completion_tokens"],
                )
            else:
                if started["event"] != "started" or finished["event"] != "finished":
                    raise ValueError("invalid benchmark usage")
                tokens = Usage(request_hash=finished["request_hash"], **usage)
            calls.append(Call(arm, tokens, finished["status"] == "FAILED"))
    if Counter(c.arm for c in calls) != expected:
        raise ValueError("incomplete call census")
    return calls


def reconcile(
    name: str, calls: list[Call], scope: Scope | None = None, invoice: Invoice | None = None
) -> dict[str, Any]:
    _, _, digest, expected = ARCHIVES[name]
    if Counter(c.arm for c in calls) != expected or (scope is None) != (invoice is None):
        raise ValueError("missing census or billing input")
    keys = Counter(c.usage.key for c in calls)
    hashes = Counter(c.usage.request_hash for c in calls)
    amounts: dict[Key, int] = {}
    statement = None
    if invoice is not None:
        if (
            scope is None
            or invoice.scope != scope
            or scope.archive_sha256 != digest
            or scope.start >= scope.end
            or any(not scope.start <= line.charged_at < scope.end for line in invoice.lines)
            or len({line.line_sha256 for line in invoice.lines}) != len(invoice.lines)
            or sum(line.amount_nanousd for line in invoice.lines) != invoice.total_nanousd
        ):
            raise ValueError("invoice scope, line identity or amount mismatch")
        counts = Counter(line.key for line in invoice.lines)
        amounts = {
            line.key: line.amount_nanousd
            for line in invoice.lines
            if counts[line.key] == keys[line.key] == 1
        }
        statement = {
            "source_sha256": invoice.source_sha256,
            "lines": len(invoice.lines),
            "matched_lines": len(amounts),
            "unmatched_lines": len(invoice.lines) - len(amounts),
            "total_nanousd": invoice.total_nanousd,
            "matched_nanousd": sum(amounts.values()),
            "unmatched_nanousd": invoice.total_nanousd - sum(amounts.values()),
            "invoice_match_rate": len(amounts) / len(invoice.lines),
            "request_match_rate": len(amounts) / len(calls),
        }
    groups = {}
    for arm in sorted(set(expected) | ({"rules-only"} if name == "confirmation-v2" else set())):
        subset = [c for c in calls if c.arm == arm]
        matched = [amounts[c.usage.key] for c in subset if c.usage.key in amounts]
        complete = (
            statement is not None
            and not statement["unmatched_lines"]
            and len(amounts) == len(calls)
        )
        groups[arm] = {
            "requests": len(subset),
            "failed": sum(c.failed for c in subset),
            "input_tokens": sum(c.usage.input_tokens for c in subset),
            "output_tokens": sum(c.usage.output_tokens for c in subset),
            "shared_request_hash": sum(hashes[c.usage.request_hash] > 1 for c in subset),
            "ambiguous_with_usage": sum(keys[c.usage.key] > 1 for c in subset),
            "matched_requests": len(matched) if invoice else None,
            "unmatched_requests": len(subset) - len(matched) if invoice else None,
            "matched_nanousd": sum(matched) if invoice else None,
            "reconciled_model_nanousd": sum(matched) if complete and subset else None,
            "infrastructure_nanousd": None,
            "labor_nanousd": None,
        }
    return {
        "schema_version": "fc8-census/1.0.0",
        "run": name,
        "archive_sha256": digest,
        "scope_basis": "external_attestation" if invoice else None,
        "statement": statement,
        "arms": groups,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run", choices=ARCHIVES)
    parser.add_argument("--scope", type=Path)
    parser.add_argument("--invoice", type=Path)
    args = parser.parse_args()
    try:
        scope = Scope.model_validate_json(args.scope.read_bytes()) if args.scope else None
        invoice = Invoice.model_validate_json(args.invoice.read_bytes()) if args.invoice else None
        report = reconcile(args.run, census(args.run), scope, invoice)
    except (OSError, ValueError):
        parser.error("cannot reconcile invalid archive or billing input")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
