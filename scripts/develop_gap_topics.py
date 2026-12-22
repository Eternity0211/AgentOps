"""Privacy-limited topic counts for new offline development diagnoses."""

import re
from collections import Counter
from typing import Any

from evaluation.structured_model import fingerprint

from scripts.develop_read_groups import DevelopmentRecorder

# A topic describes a mention, never the materiality of a missing observation.
TOPICS = {
    "METRICS": {"metric", "metrics", "p95", "latency", "throughput", "error_rate"},
    "LOGS": {"log", "logs", "logging"},
    "TRACES": {"span", "spans", "trace", "traces", "tracing"},
    "DEPLOYMENT": {"deployment", "deployments", "release", "rollout", "version"},
    "CONFIGURATION": {"config", "configuration", "settings"},
    "TOPOLOGY": {"topology", "dependencies", "dependency"},
    "RETENTION": {"gc", "retention", "heap", "allocations"},
}


def topics(items: tuple[str, ...]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for item in items:
        tokens = set(re.findall(r"[a-z0-9_]+", item.casefold()))
        hits = [name for name, terms in TOPICS.items() if terms & tokens]
        counts[hits[0] if len(hits) == 1 else "MIXED" if hits else "UNKNOWN"] += 1
    return dict(sorted(counts.items()))


class GapRecorder(DevelopmentRecorder):
    """Annotate the existing validated event in one write, without changing the report."""

    def record(self, event: dict[str, Any]) -> None:
        if event.get("kind") == "validated-diagnosis":
            if not self.reports or event["round"] != len(self.reports):
                raise ValueError("unbound diagnosis round")
            report = self.reports[-1]
            if event["report_hash"] != fingerprint(report.model_dump(mode="json")) or event[
                "missing_count"
            ] != len(report.missing_evidence):
                raise ValueError("unbound diagnosis report")
            if len(event["candidates"]) != len(report.candidates):
                raise ValueError("candidate count mismatch")
            candidates = []
            for row, candidate in zip(event["candidates"], report.candidates, strict=True):
                if (
                    row["rank"] != candidate.rank
                    or row["candidate_id"] != candidate.candidate_id
                    or row["missing_count"] != len(candidate.missing_evidence)
                ):
                    raise ValueError("unbound candidate")
                candidates.append({**row, "missing_topics": topics(candidate.missing_evidence)})
            event = {
                **event,
                "candidates": candidates,
                "missing_topics": topics(report.missing_evidence),
                "missing_topics_version": "1.0.0",
            }
        super().record(event)
