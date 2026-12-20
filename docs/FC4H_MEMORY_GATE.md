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
instance. It cannot establish full-window coverage.

## Local development pair on 2026-12-20

Run `python -m evaluation.run_memory_development` only against the isolated
Compose simulator. This creates checkout records and temporarily recreates
the order container. The harness checks the published loopback gateway,
requires a baseline version and no active injection, and uses a fresh
directory under `artifacts/recall-dev`. It records checkout windows, Gateway
audits, evidence and an evaluator-only summary outside Git. The collector
sees an opaque incident and the same service for each arm. Cleanup is scoped
to the injection run ID. A cleanup checkout carries no recovery credit.

The first preflight used the legacy port and stopped before injection.
In `run-374a2625ce61` the fault trace request raised ToolGatewayError after
an HTTP error. Cleanup returned zero, version 1.0.0 and HTTP 200. The exact
HTTP cause was not established. The revised harness extends the window by
two seconds to avoid equal integer Tempo bounds and waits eight seconds for
export. It preserves the window before reading telemetry.

Development run `run-8e2b729383ff` produced the following observations.

| Arm | Checkout 200 | Spans retained | Spans dropped | Retention readings | Gate |
| --- | ---: | ---: | ---: | ---: | --- |
| Baseline | 6/6 | 25 | 2 | 0 | FAIL |
| Injected | 6/6 | 21 | 34 | 6 | FAIL |

Allocation counters 1 through 6 included BEFORE at 3 and AFTER at 4.
Both summaries were truncated. The injected case also fell below the
quality floor. Neither arm reached the metrics query. The control was
refused and the injected fault was missed. Cleanup exited zero and restored
1.0.0 with a successful checkout. These observations establish neither
recall improvement nor the absence of errors across all requests.

## Scoped acquisition on 2026-12-20

The development adapter applies `memory-attributes/1.0.0` to each returned
trace before enforcing the 12,000-character budget. It keeps the requested
service's memory fields and span end, counts out-of-scope spans separately,
and refuses oversized projections, replayed IDs or ambiguous service names.
The parser checks that scanned spans equal excluded spans plus retained
records. An eight-trace search never proves full coverage.

In `run-381267f32284` both searches returned no spans after eight seconds.
A later diagnostic check found seven and eight trace IDs in those windows.
Both refusals stand. Version 1.1.0 waits 30 seconds in both arms before
acquisition. This adds development harness time and gives no latency credit.

In `run-4b91752c4fe4` the baseline excluded 57 of 57 spans and failed the
Gate. The injected arm excluded 48 of 54 spans and retained six readings
with zero summary drops. The Gate resolved two references and refused for
missing evidence. The 109 ms post-GC Prometheus window returned no request
series. An empty series cannot establish zero errors. Both runs had six
successful checkouts per arm, zero cleanup exit status, restored version
1.0.0 and HTTP 200 after cleanup. Both fault cases remain misses.

The local resident memory series belongs to Prometheus itself.

## Process retention experiment

Run `python -m evaluation.run_memory_development --resident` in the isolated
simulator. Omitting the flag retains the HTTP error experiment. The new
development hypothesis concerns process resource growth only. It gives no
credit for request impact, attribution to a deployment or recovery.

The fixed read-only `order-rss-anon/1.0.0` query samples Linux RssAnon from
the single Python child of docker-init in the order container. The caller
cannot supply code, paths or a process ID. The two Gateway calls bracket
the checkout window, including the final two-second settling period. A third
call retrieves memory trace attributes after the export wait. Each call
has its own immutable artifact, tool audit and reference. The resolver
checks all three before the standard Gate evaluates the claim.

The development rule requires matching PID namespace, PID and process
start ticks, one workflow, distinct calls and at most 30 seconds from
the start of the first probe to the end of the last. The chronological
retention test still requires continued growth after GC. Anonymous resident
growth must cover at least the increase between the first and last retained
byte readings. This conservative threshold can miss growth if unrelated
memory is freed. Other allocations can also contribute to resident growth.

Local run `run-25fa6e7c243c` on 2026-12-20 produced one development pair.

| Arm | RssAnon change (bytes) | Trace readings | Retained change (bytes) | Gate |
| --- | ---: | ---: | ---: | --- |
| Normal | +2,482,176 | 0 | unavailable | FAIL |
| Injected | +5,853,184 | 6 | +5,242,880 | PASS |

All twelve checkouts returned HTTP 200. Both arms referenced three artifacts.
Cleanup exited zero, restored 1.0.0 and returned HTTP 200 on the follow-up
checkout. This is a single development observation with a fixed arm order.
The HTTP experiment's earlier misses remain recorded. A larger paired cohort
and frozen disjoint confirmation are still required before claiming gains.

## Four paired development runs

The [resident development results](../evaluation/recall_development/resident-v1.json)
exclude the earlier pilot. The runner wrote the schedule before injection.
Each row below uses a separate control incident and fault incident. All 44
workload checkouts returned HTTP 200. All four cleanup checks observed
version 1.0.0 and a successful checkout. Acquisition failures were zero.

| Pair | Requests per arm | First arm | Control Gate | Fault Gate | Fault anonymous growth (bytes) | Trace growth (bytes) |
| --- | ---: | --- | --- | --- | ---: | ---: |
| 1 | 5 | Control | FAIL | FAIL | 3,411,968 | 4,194,304 |
| 2 | 6 | Fault | FAIL | PASS | 5,795,840 | 5,242,880 |
| 3 | 6 | Control | FAIL | PASS | 5,795,840 | 5,242,880 |
| 4 | 5 | Fault | FAIL | PASS | 4,730,880 | 4,194,304 |

The first fault missed the resident threshold by 782,336 bytes. The same
workload passed in the reverse order. No case was retried. The sample is too
small to isolate an order effect. The four controls had no retention readings,
so the cohort cannot estimate false positives on benign retention.

| Descriptive measure | Observed | Wilson 95% interval |
| --- | ---: | ---: |
| Gate recall | 3/4 | 30.1% to 95.4% |
| Gate precision | 3/3 | 43.9% to 100% |
| Control refusal | 4/4 | 51.0% to 100% |

These intervals describe repeated simulator runs subject to shared lab
conditions. Median times from the first probe to Gate evaluation were
33,558 ms for controls and 33,609.5 ms for faults. They include the fixed
export wait. No provider calls were made. Infrastructure cost was unmeasured.
These data do not measure Top-1 accuracy, recovery, or a change in recall.

### Reproduction

Run `python -m pytest --no-cov tests/unit/test_resident_cohort.py` to
recalculate the committed score. The full replay test requires the private
archive. With that archive, run the following from the repository root.

```powershell
python -m evaluation.score_resident_cohort artifacts/recall-dev/63387b2eda5343b6ae2b28da269047c0 --verify evaluation/recall_development/resident-v1.json
```

Replay checks all 24 references at each decision's original UTC time,
including the call events, ownership, artifact integrity, outcome and
refusal reasons. The published report binds each pair to its local files
by digest. Raw telemetry stays outside Git. To collect a new development
cohort in the isolated simulator, run `python -m evaluation.run_resident_cohort`.
It recreates the order container and writes a new directory. Score that
directory without `--verify`. Stop on an unverified cleanup. Missing fault
observations count against recall and missing controls earn no refusal credit.

## Continuous growth controls

The optional `process-retention-v2` rule adds three checks for this bounded
simulator. Each observation after the first must show one more allocation,
a strictly larger retained byte count and an unchanged release counter.
These checks preserve the existing RSS, GC chronology, provenance and Gate
requirements. A plateau or missing allocation can also occur during a real
leak, so v2 may sacrifice recall. The original `--resident` mode and the
published v1 cohort remain unchanged.

Run `python -m pytest --no-cov tests/unit/test_resident_controls.py`.
The simulator allocates real 4 KiB and 64 KiB chunks and emits OpenTelemetry
spans in process. Each case has seven operations. The test uses a local
HTTP fixture for Tempo and a consistently favorable synthetic RSS increase
of seven chunks to isolate trace checks. Both rules evaluate the same three
stored references. Each row below was checked at both chunk sizes.

| Operations | v1 | v2 |
| --- | --- | --- |
| Seven consecutive allocations | PASS | PASS |
| Six allocations then release all | FAIL | FAIL |
| Four allocations, one release, two allocations | FAIL | FAIL |
| Five allocations then two observations at the cap | PASS | FAIL |
| Release and rebound with the release span omitted | PASS | FAIL |
| Seven allocations with the fifth span omitted | PASS | FAIL |

A missing span makes a series incomplete. The last row is a refusal on
insufficient evidence even though the process kept growing. These fixture
results do not estimate a production false-positive rate.

With the private archive available, the same test replays v2 against the
four earlier development pairs. All eight decisions and reference sets
match v1, including the first fault miss. On 2026-12-20 a fresh isolated
Docker smoke run, `run-c15371a1756f`, used
`python -m evaluation.run_memory_development --continuous`. The control
was refused and the injected case passed. Each referenced three artifacts
and completed six HTTP 200 checkouts. Cleanup restored version 1.0.0 and
a successful checkout. The smoke run stays separate from the original
cohort. No independent confirmation or improvement claim follows from it.
