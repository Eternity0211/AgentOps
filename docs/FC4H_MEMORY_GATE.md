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
The next step is to collect these observations via bounded read-only Gateway
queries on separate development incidents and measure acquisition failures.
Freeze a fresh disjoint cohort before confirmatory scoring. Published datasets,
runtime behavior and frozen classifiers remain unchanged.
