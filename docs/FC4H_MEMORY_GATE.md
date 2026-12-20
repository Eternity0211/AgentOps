# FC4h development memory evidence

The offline evaluator in `evaluation/recall_memory_gate.py` accepts a candidate
claim and an independently supplied service scope. It reads the exact bytes
seen by the application resolver. Existing Gate failures return unchanged.
A passing claim also needs two direct, injection-free supporting records
whose service query and payload agree with that scope.

* A `retention.v1` trace contains 5 to 256 strictly chronological UTC
  second readings, a byte limit and cumulative allocation and release counts.
  Require growth before collection, ordered complete GC cycles, no reclamation
  and further growth after the last cycle.
* A `request-errors.v1` metric records failed requests after that cycle
  within the trace series. Both sources must cover their own observations.

Invalid or incomplete data declares a material gap to the unchanged Gate.
A pass establishes support for a retention hypothesis only. It grants no
execution authority. Request errors alone cannot establish causation.

Run `python -m pytest --no-cov tests/unit/test_evidence_gate_resolution.py`.
The synthetic positive and paired controls exercise the resolver and Gate
with in-memory storage. They provide no estimate of recall improvement.

## Development acquisition

Call `evaluation.collect_recall_memory.collect_memory_evidence` with a fresh
artifact directory, incident, authorized principal, simulator service, UTC
bounds and an append-only journal. The local v2 Gateway reads Tempo first.
The parser checks the stored query against the artifact provenance and
orders span ends at nanosecond resolution. Missing counters, dropped summary
records and ambiguous GC cycles prevent a second call. With sustained growth,
the metrics window starts at the first whole millisecond strictly after the
last GC and ends at the last observed whole millisecond. Require a Prometheus
5xx increase of at least one at that evaluation time. The increase is a
window estimate. It does not locate individual errors.

The resolver reads the stored bytes again for the decision. Gateway errors
propagate with tool audit records. Count these errors as failed acquisitions
when scoring a cohort. The journal records Gate outcomes and evidence IDs.

Run `python -m pytest --no-cov tests/unit/test_collect_recall_memory.py`
to exercise both paths with HTTP fixtures and filesystem artifacts.
A separate 90-second local order probe ending around 04:14 UTC on 2026-12-20
returned eight spans with no retention readings. The Gate refused for
missing evidence and insufficient independent sources. No fault was injected.

The local search is capped at eight traces and assumes a single simulator
instance. It cannot establish full-window coverage. A live paired development
cohort and a fresh disjoint confirmation remain outstanding. Keep frozen
classifiers, runtime behavior and published cohorts unchanged.
