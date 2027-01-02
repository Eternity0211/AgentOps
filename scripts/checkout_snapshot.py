"""Lossless, read-only development snapshots. No evaluator labels or history."""

import json
from dataclasses import dataclass
from typing import Any

from evaluation.live_evidence import ExperimentEvidence
from evaluation.structured_model import fingerprint

from scripts.checkout_context import build
from scripts.database_checkout import PLAN

Row = dict[str, Any]
# Policy alone cannot distinguish the two outer resident probes.
SLOTS = tuple(
    (service, source, policy, ("before", "after")[i] if i < 2 else "interval")
    for i, (service, source, policy) in enumerate(PLAN)
)


@dataclass(frozen=True)
class CheckoutSnapshot:
    incident: str
    payloads: tuple[bytes, ...]
    digest: str

    @classmethod
    def capture(cls, store: ExperimentEvidence) -> "CheckoutSnapshot":
        context = build(store)
        rows = context["reads"]
        if [r["id"] for r in rows] != context["evidence_ids"]:
            raise ValueError("unbound read IDs")
        payloads = tuple(json.dumps(row, sort_keys=True, allow_nan=False).encode() for row in rows)
        incident = context["incident_id"]
        return cls(incident, payloads, fingerprint([incident, SLOTS, rows]))

    def materialize(self, *, expected: str) -> list[Row]:
        rows = [json.loads(raw) for raw in self.payloads]
        if (
            len(rows) != len(SLOTS)
            or self.digest != expected
            or fingerprint([self.incident, SLOTS, rows]) != expected
        ):
            raise ValueError("snapshot mismatch")
        if len({r["id"] for r in rows}) != len(SLOTS) or any(
            (r["service"], r["source"]) != slot[:2] for r, slot in zip(rows, SLOTS, strict=True)
        ):
            raise ValueError("ambiguous slots")
        return rows

    def read(self, slot: tuple[str, str, str, str], *, expected: str) -> Row:
        return self.materialize(expected=expected)[SLOTS.index(slot)]
