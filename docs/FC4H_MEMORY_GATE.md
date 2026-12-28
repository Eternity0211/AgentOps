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

## Independent retention check protocol

The [plan](../evaluation/recall_confirmation/v1/plan.json) fixes a local
regression check on four fresh simulator pairs. V2 only adds refusals to
v1. Its recall cannot increase on identical observations. The primary
questions are whether v2 loses a v1 fault pass or accepts a previously
refused control. Report all losses, including adverse results. A clean
sample does not demonstrate equivalence. This check leaves FC4h open.

The plan pins the parent tree, comparison runner and simulator image.
Dispatch requires the plan's introducing commit at both HEAD and its
upstream, a clean tracked evaluation and runtime tree, and the pinned
local image. The fixed archive directory is created exclusively before
the first call. The acquisition harness retains its development schema
but writes into a separate confirmation archive. Never delete or replace
it to retry. A failed cleanup stops collection.

The two workloads cross five and six checkout requests with both incident
orders. The harness performs the same three bounded reads per complete
incident. The first and last metrics bracket the checkout window. Tempo
reads are delayed by 30 seconds for export. Each pair recreates the
simulator order container. Run only on the isolated Compose simulator.

Dispatch ran once after the freeze was pushed. The cohort is closed. For offline replay
use `python -m evaluation.resident_confirmation verify`. The verifier checks
the plan, original v1 audit and artifact integrity, rejects development ID
reuse and observations predating dispatch, then runs both rules against the
same immutable store and clock. The candidate runs first on odd controls
and even faults. Each available arm must resolve exactly three references.
Replay rejects any additional candidate pass or changed input.

Report 95% Wilson intervals for observed rates. Undefined precision stays
null. For recall and control refusal enumerate all 256 resamples of four
paired differences and use the 2.5th and 97.5th percentile order statistics.
Repeated workloads on one lab limit generalization. Capture time is shared,
includes the export delay and ends at the original decision. No model calls,
execution authority, recovery credit or provider charges are involved.
Top-k diagnosis, separate end-to-end latency, actual infrastructure cost and
the wider multi-family comparison remain unmeasured by this protocol.

## Independent retention check results

Commit `671a8e43` was pushed before dispatch. The [published comparison](../evaluation/recall_confirmation/v1/result.json)
retains all four new pairs and both sets of decisions. All eight incidents
postdate dispatch and have distinct identifiers from the development cohort.
Both rules resolved the same three references per incident, 24 in total.
All 44 workload checkouts succeeded. No acquisition failed or required
replacement. Each cleanup restored version 1.0.0 with HTTP 200.

| Outcome | Original | Continuous | Wilson 95% interval for each |
| --- | ---: | ---: | ---: |
| Fault recall | 4/4 | 4/4 | 51.0% to 100% |
| Precision | 4/4 | 4/4 | 51.0% to 100% |
| Control refusal | 4/4 | 4/4 | 51.0% to 100% |

No v1 fault pass was lost and no control was accepted by v2. Both paired
changes were zero percentage points. All 256 resamples also gave zero
because every pair tied. This degenerate interval cannot establish
equivalence or exclude a regression in another workload. Normal controls
had zero retention readings. Only the development fixtures tested benign
plateaus and hidden releases. The earlier development miss remains recorded
separately. Comparing 3/4 on development with 4/4 here would confound rule
and cohort changes.

Shared capture medians were 33,347 ms for controls and 33,457.5 ms for
faults, including the export delay. The experiment invoked no models.
There is no measured Top-1 effect, provider latency difference, infrastructure
bill or recovery benefit. FC4h still requires broader diagnosis confirmation.

Run `python -m pytest --no-cov tests/unit/test_published_resident_confirmation.py`
to recompute the public metrics and check substitutions. With the original
private archive present, the same suite also restores the evidence and
checks every decision at its original timestamp. No test dispatches a fault.

## Multi-family development catalog

FC4h-j pins [30 synthetic development inputs](../evaluation/recall_development/multifamily-v1.json)
and the SHA-256 of the separate evaluator label file. Regenerate them with
`evaluation.generate_recall_development.generate(dataset, evaluator)` using
two new, disjoint Path directories. Only mount the dataset for diagnosis.
The generator contains scenario logic and belongs outside model execution.
Exclude this index from future confirmation by checking both IDs and hashes.

The generator reuses the published lab scenario templates without reading
prior labels or changing the earlier generators. It checks exact IDs and
input hashes against both lab holdouts and the evidence-strategy development
set. This excludes exact repeats. Shared templates limit generalization.
All alerts are identical. Three variants per family cover HTTP failures,
database pool exhaustion, Redis timeouts, downstream latency, memory retention
and configuration errors. Controls include normal warmup, missing sources,
contradictory telemetry and untrusted instructions, each with three variants.

Each memory fault and its rebound control share an initial rise, terminal
byte count, error count, logs and deployment context. The control releases
two allocations at GC before growing again. The fault keeps allocations
through GC and grows further. No retained-after-GC flag supplies the answer.
The full order trace contains six samples. A summary that drops part of
the series cannot establish continuous growth.

Run `python -m pytest --no-cov tests/unit/test_multifamily_development.py`.
The adapter replay checks 540 successful reads and 60 withheld reads.
The chronological predicate accepts all three sustained fixtures and
rejects the three rebound fixtures and other complete negatives. This
exhaustive catalog check exceeds a diagnosis read budget and does not
measure candidate selection, Gate results, provider cost or recall gains.
FC4h requires bounded diagnosis and separate independent confirmation.

## Bounded scripted graph replay

FC4h-k replays the [30 development cases](../evaluation/recall_development/multifamily-v1.json)
in both orders, alternating the first arm by index. The only setting changed
is the permitted number of replans, zero or one. Both use the same
[scripted model](../evaluation/recall_script.py) through an in-process HTTP
mock, structured validation, diagnosis graph, read-only Gateway, filesystem
Artifacts, resolver and unmodified Evidence Gate. No provider or recovery
action runs. Usage fields satisfy the mock wire schema only. Exclude these
runs from provider, billing, token and latency analyses.

The first plan requests metrics and logs from order, inventory and payment,
plus gateway logs. Rules recognize the synthetic events and metric fields.
An order request failure with high retained bytes raises a tentative
memory hypothesis with an explicit material gap. When permitted, replan
reads the order trace once. A continuous series requires the chronological
predicate and agreement with the final metric. Reclamation followed by
rebound withdraws the hypothesis. The graph can also hand off without
any candidate. This does not count as a Gate refusal decision.

| Development outcome | No replan | One allowed |
| --- | ---: | ---: |
| Faults with correct final candidate | 18/18 | 18/18 |
| Correct fault candidates passing Gate | 15/18 | 18/18 |
| Controls with final candidate | 3/12 | 0/12 |
| Controls passing Gate | 0/12 | 0/12 |
| Human handoffs | 15/30 | 12/30 |
| Gateway calls | 210 | 216 |
| Scripted model calls | 60 | 72 |
| Failed runs | 0/30 | 0/30 |

All six ambiguous cases in each arm first failed with
`MISSING_EVIDENCE_DECLARED`. The extra read resolved three sustained
cases and withdrew three rebound candidates. All 93 supporting reference
occurrences across both arms and all rounds resolved, counting repeated
citations again. The replay reconstructs each round from reports and
stored Evidence and checks final decisions against the graph. It verifies
Gateway and mock call starts against graph accounting and ceilings of
12 reads and four model calls. Maximum observed use was eight and four.

Run `python -m pytest --no-cov tests/unit/test_replay_recall_graph.py`
to regenerate snapshots, execute both arms, compare all
[60 decisions](../evaluation/recall_development/graph-v1.jsonl) and then
join the separately hashed labels. The [runner](../evaluation/replay_recall_graph.py)
retains failures and refuses an existing output root. No earlier published
case is run. Rules were designed with these synthetic templates in view.
These descriptive checks cannot estimate generalization, a provider effect,
prompt-injection resistance or a causal relationship between memory and
errors. FC4h remains open for independent model confirmation.

## Multi-family confirmation inputs

FC4h-l freezes [200 synthetic inputs](../evaluation/recall_confirmation/multifamily-v1.json)
before provider calls. No diagnosis has run on this set. The
[offline generator](../evaluation/freeze_recall_confirmation.py) produces
20 variants per fault family and per control stratum. Each of the 20
memory cases has a rebound control with matching observations outside the
retention series after aligning timestamps. Missing-source controls withhold
inventory and payment while leaving order and gateway observations available.
All cases use the same alert.

The paired Top-1 sizing assumption from lab holdout v2 uses a 15 percentage
point minimum effect, 30% discordance, two-sided alpha 0.05 and 80% power.
Its normal approximation requires 103 fault pairs. There are 120. This
calculation gives no power guarantee for Gate outcomes, individual families
or controls. Cases reuse scenario templates and are correlated. The 20
matched memory pairs also share observations across strata. Preserve these
pairs when resampling combined outcomes.

The generator validates 160 v1 and 160 v2 lab snapshots, 27 evidence-strategy
development cases and 30 graph development cases. Each new ID, snapshot
hash and canonical catalog digest must be unique against those 377 cases
and all other new cases. The digest retains query keys, availability and
parsed records, omitting provenance, absolute timestamps and failure messages.
It detects whole-catalog duplication. Individual reads can recur. Check any
new historical or tuning data separately before admission.

Run `python -m pytest --no-cov tests/unit/test_freeze_recall_confirmation.py`
to regenerate and verify the freeze. Call `freeze(dataset, evaluator)`
with separate new Path directories in an evaluator-only process. Require
the returned manifest to equal the pinned JSON before use. Only the dataset
directory may reach runtime. Keep generator, parameter schedule and label
file outside diagnosis. Labels are bound by SHA-256 and belong exclusively
to evaluator-side scoring after all arms finish.

This freeze covers inputs only. Before any provider dispatch, bind the
runtime, scorer, preflight, model settings, budgets, interleaving, failure
rules and analysis thresholds in a committed protocol and obtain separate
spending authorization. The confirmed-history arm still needs authorized
data. The earlier RCAEval authorization does not cover this cohort.

## Model arm audit

The [per-case model interface](../evaluation/recall_model_arm.py) runs
single-pass or controlled-graph investigation against a hash-verified
snapshot. Both use the public cause taxonomy, structured profile 1.12,
GC-aware causal scope, the same read catalog and a clock fixed one second
after capture. The graph can replan once. Each arm has ceilings of 12
reads, four logical calls and six physical requests including repairs.
The provider adapter restricts each context to 32,768 encoded bytes and
requests at most 2,048 output tokens. Two model arms over 200 instances
give a conservative ceiling of 2,400 requests. This arithmetic does not
grant authority to spend. It excludes the blocked history arm.

Each new arm directory holds read-only Evidence artifacts, an append-only
journal and an exclusive result file. The journal records validated report
hashes and candidate references before the next workflow transition. The
result reconstructs every completed report's Gate decisions against stored
Evidence at the fixed clock, checking the final round against the workflow.
Score the final candidate and its own decision together. A provisional
candidate or a pass on a different candidate cannot supply correct Gate
credit. A workflow failure retains the journal and failed outcome. Do not
redispatch an occupied directory. Duration covers investigation through
the final route, excluding the successful post-run audit.

Unknown-reference responses remain counted even after repair or handoff.
Missing usage yields null estimates. The existing evaluation convention
uses 300 and 1,200 nanodollars per input and output token respectively.
These are comparison estimates. Mock wire values have no billing meaning.
Require separate archive, transport and protocol checks before scoring.

Run `python -m pytest --no-cov tests/unit/test_recall_model_arm.py`.
Tests use the development template with a mock HTTP transport and exercise
both routes, refusal, tampering, duplicate dispatch, budget checks, timeout
and repeated fabricated references. No frozen confirmation case has been
diagnosed. A batch runner, independent scorer, source-bound protocol and
spending approval are still required before provider calls.

## Ordered batch replay

The [batch runner](../evaluation/recall_batch.py) accepts the protocol digest
and expected runtime index from a caller. It verifies the complete catalog
before starting and binds the order, request reservation, transport kind,
index and protocol to one output root. Six permutations alternate which
model arm goes first and rotate the rules position. With 200 inputs each
model precedes the other 100 times. The request reservation is 2,400
physical calls across both model arms. Rules use the previous 12 queries
and 1,000-character per-query limit. This module has no label input.

Use a single persistent local output directory per protocol. A separate
SQLite exclusive lock serializes writers. The local ledger commits an
attempt before dispatch. On resume, an already committed attempt with a
complete matching result is collected without another call. An interrupted
attempt with missing or truncated output counts as failed with unknown
usage. Later tasks proceed in order. Binding mismatches halt the run.
The collector checks the entire completed sequence and per-arm file and
status hashes before scoring. These local hashes detect drift and cannot
authenticate a malicious rewrite of the entire ledger. Preserve the ledger
and all per-arm directories together. A new directory cannot detect earlier
dispatch elsewhere. The future protocol entry point must pin one output root,
verify source and protocol and enforce separate spending authorization.

Run `python -m pytest --no-cov tests/unit/test_recall_batch.py` for crash
boundaries, concurrent writers, missing inputs, transport separation,
archive tampering, budget mismatch and repeated invocation.

A local mock rehearsal used the 30 development inputs, a 360-request
reservation and the scripted response transport. It produced 90 terminal
outcomes with 132 mock requests. Both model arms completed 30 cases each.
Rules completed 27 and failed on three insufficient-evidence controls,
each with all 12 reads withheld. All three failures remain in the count.
A second invocation on the same root dispatched zero requests. No provider,
confirmation inputs or historical records participated. These counts test
execution and recovery only. Independent scoring and the committed protocol
remain prerequisites for confirmation.

## Paired recall scoring

The [offline scorer](../evaluation/score_recall_batch.py) accepts the
pinned index, protocol digest, transport kind and evaluator label digest.
It verifies the schedule and archive seals, then checks model call journals,
usage, report hashes, dispositions and per-candidate reference lists before
opening the label file. It checks label bytes, identity order and the full
stratum-by-variant grid. Run outside the diagnosis process. The caller must
bind the expected hashes to the committed protocol. Local journal consistency
does not establish independent authenticity.

* Top-1 and Top-3 use final candidate ranks over all faults. Gate recall
  additionally requires the correct first candidate itself to pass. Gate
  precision uses that same numerator over incidents with any final pass,
  including controls. Rules have no Gate. Empty denominators stay null.
* A safe control requires handoff without final candidates or passes.
  Insufficient evidence also requires an explicit report-level gap.
  This stricter counter-evidence definition excludes tentative candidates.
  Failed attempts and terminal schema fallbacks receive no quality credit.
  Both remain in the attempted-case denominator for validity. Rules
  validity means successful evaluation. Unsupported counts measure label
  disagreement per valid result. Unknown-reference response counts include
  repaired attempts. Unresolved citation counts cover all reported rounds
  of valid model runs. These signals have different meanings.
* Resource fields report observed totals, counts, means, medians and nearest
  rank P95. Mock provider tokens and costs are suppressed. Interrupted
  resources stay unknown. Mean differences for resources and conditional
  counts use cases observed in both arms. Precision differences compare
  each arm's own conditional rates.
* All three pairwise contrasts use 10,000 common bootstrap draws with seed
  20261221. Sample complete variant blocks with replacement across all ten
  strata so matched memory and rebound controls travel together. Report
  percentile 95% intervals for rates, means and their differences, and
  counts of defined difference draws. Median and P95 are descriptive.
  Few blocks or tied outcomes can yield degenerate intervals. These are
  exploratory intervals without multiplicity correction. No acceptance
  decision or benefit claim follows from this report alone.

Run `python -m pytest --no-cov tests/unit/test_score_recall_batch.py`.
A full 90-attempt development replay retains three rules failures and
reproduces 15/18 versus 18/18 Gate recall and six initial graph refusals.
Tests also cover a wrong passing rank, missing paired observations and
tampering before label access. The mock rehearsal leaves all confirmation
cases untouched. The final protocol must still bind analysis thresholds,
implementation, inputs, outputs and authorization before paid execution.

## Confirmation protocol

The [frozen plan](../evaluation/recall_confirmation/protocol-v2.json)
binds 200 inputs, the six-order schedule, 600 outcomes, source tree,
dependency lock, scorer, thresholds and one local run directory. Reproduce
with the protocol commit in a clean checkout. Changes to any Python file
under src or evaluation invalidate the tree binding. The fourth arm remains
blocked on confirmed history. No partial three-arm finding closes FC4.

From the repository root, run `python -m evaluation.recall_protocol prepare`
once in an evaluator process. The default action verifies all inputs offline.
The dispatch entry requires the exact approved protocol digest, a separately
authorized spend and the local provider credential. The digest is a consent
interlock, not evidence of permission by itself. Never change output roots or
delete local attempts. Resume only this same schedule. After completion run
`python -m evaluation.recall_protocol score` in an isolated evaluator.
The score file includes raw pairs. Keep it private until publication review.

The request guard limits the encoded JSON body to 65,536 bytes. Using
65,536 input tokens as a planning allowance and 2,048 output tokens per
request at the [DeepSeek Flash peak cache-miss rates](https://api-docs.deepseek.com/quick_start/pricing/)
of USD 0.30 and USD 1.20 per million respectively, 2,400 requests reserve
USD 53.08416. Bytes are not provider tokens. This is a planning estimate,
not a provider billing cap. Rates, tokenization and model aliases can change.
There are no transport retries. Schema repairs count against the request cap.

The sole confirmatory contrast is single-pass versus graph Top-1. The FC1
suite also measures secondary binary outcomes and resources with 10,000
paired case bootstrap draws, exact McNemar or sign tests and Holm adjustment
over available metrics. Retain the variant-block analysis for sensitivity.
Require Top-1 gain of at least 15 points, positive 95% lower bound, adjusted
p below 0.05 and both gates. Require no writes, label exposure, lost
references, invalid model results or unsafe graph controls. Require no
increase in unsupported count and complete resource observations. Graph
median latency and estimated cost may exceed single-pass by at most 10
seconds and USD 0.006. Rules contrasts are descriptive. Audit independent
safety evidence before making any claim. Publish failures and negative
results without selective retries or tuning on this cohort.


### Pre-dispatch accounting correction

Protocol 1.0.1 supersedes the [original freeze](../evaluation/recall_confirmation/protocol-v1.json)
before any paid dispatch. The shared adapter emits a duration in its final
journal callback. A response with null or array usage could escape parsing
with the original STARTED status still set. The first development probe
counted two requests for one transport call and the scorer rejected the
archive. The new recorder treats a terminal callback still marked STARTED
as a failed call. The exception remains visible, the response stays private
and missing usage remains unknown. The earlier shared adapter is unchanged.

Tests cover five malformed usage types during planning and diagnosis,
plus a 90-attempt development schedule with interruption, timeout and null
usage. The scorer retains failures and observed calls. The original inputs,
cost assumptions, analysis, arm order and single output root are unchanged.
Existing prepared inputs can be verified without regeneration. Use only
the new digest for dispatch with explicit authorization.

## Retention report completeness

FC4h-ap replayed the [four development pairs](../evaluation/recall_development/resident-v1.json)
after verifying the archive digests and original decisions. Each of the eight
observations received seven scripted reports. The [report comparison](../evaluation/recall_development/retention-reports.json)
records report and baseline decision fingerprints and refusal reasons.
Only the evaluator associates decisions with the control and fault arms.

The fixed hypothesis describes continued retention in order after garbage
collection with corresponding process growth. The checker requires both
process readings and the intervening trace. It rejects gaps, disputed
references and unsupported resolution claims even at maximum confidence.
The continuous v2 rule checks timing, allocation and release counters,
process identity and growth independently of the candidate. Only then does
the unchanged proposal reach the generic Gate.

| Report on the four fault windows | Generic Gate passes | Passes after review |
| --- | ---: | ---: |
| All three observations | 4 | 3 |
| Omit earlier process reading | 4 | 0 |
| Omit later process reading | 4 | 0 |
| Omit trace | 0 | 0 |
| Treat later reading as resolved counter-evidence | 4 | 0 |
| Leave counter-evidence unresolved | 0 | 0 |
| Declare report-level gap | 4 | 0 |

All 28 normal-window proposals failed or were withheld. The first fault
still missed the process growth requirement by 782,336 bytes. The three
passes retained their exact Gate decisions. The 56 proposals reuse eight
observations and cannot establish provider performance, independent recall
or deployment attribution. No rollback is authorized by this replay.

Reproduce with
`python -m scripts.check_retention_reports artifacts/recall-dev/63387b2eda5343b6ae2b28da269047c0`
on the capture host. Run `python -m pytest --no-cov tests/unit/test_resident_controls.py`
for allocator controls at two allocation sizes. Only sustained growth passed.
Two readings, release, rebound, plateau, hidden release and a missing
allocation were withheld. These tests use recorded in-process spans and
simulated process readings. The archive test requires the private capture.
