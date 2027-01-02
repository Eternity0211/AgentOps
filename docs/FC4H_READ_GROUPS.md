# Read group development experiment

The [200-case result](FC4H_CONFIRMATION_RESULT.md) recorded eleven domain
errors after the first planning call and before a tool read. The archived
exception class and plan hash cannot distinguish over-wide parallel groups,
duplicate requests, missing calls or other compiler rejections. Do not
assign those failures to one cause or use these cases for tuning.

The [local experiment](../scripts/develop_read_groups.py) runs only with
a mock HTTP transport. It tests whether a structurally valid read plan can
fit the existing budgets by splitting groups. The schema checks that
dependencies reference earlier steps. The graph dispatches groups by
ascending number and runs members of a group concurrently. A dependency
inside one group therefore also needs a barrier.

The candidate preserves group order, walks steps in their original order
within each group, and starts a new group at the width limit or before a
dependent step. It never merges groups. It refuses a dependency pointing
to a later group and leaves already compliant plans unchanged. It records
the original request hash, original and effective proposal hashes, width,
decision and effective group numbers on success. The graph compiles the
result again with the existing registry and budgets before dispatch.
No tool arguments, Evidence, diagnosis or Gate rules change.

## Reproduction

Run `python -m pytest --no-cov tests/unit/test_develop_read_groups.py`.

* One constructed seven-read proposal passes structural validation and
  fails compilation against a width of four. Splitting into four and three
  retains every query. Each group's worst case is 20 seconds. A 39,999 ms
  overall deadline still fails compilation.
* A separate dependency fixture requires groups of one, four, one and one.
  Reverse dependencies, invalid widths, duplicate queries, an unsupported
  write, an out-of-scope service and a missing call remain refused.
* The synthetic graph fixture executes seven reads and two mock model
  calls. The final Gate passes. No real request, execution action or
  assessment on held-out inputs was performed.

The experiment has no production or paid dispatch path. The frozen source
tree remains unchanged. Further development should record categorized
compiler failures before drawing conclusions about frequency or recall.

## Same-service companion reads

Run `python -m pytest --no-cov tests/unit/test_develop_companion_reads.py`.
The [mock-only adapter](../scripts/develop_companion_reads.py) first uses
the same group partitioner as its control. On an initial local read-only
plan it compiles the proposal, then considers only services already queried
for metrics or logs. It appends the missing counterpart from the catalog
in a single additional group, subject to available steps, calls and width.
The amended plan must compile before dispatch. Replans remain unchanged.
The journal records proposal hashes and counts without raw model output.

The test generates the 30 pinned development inputs and runs the controlled
graph twice per input. Both scripted planners start with metrics for order,
inventory and payment. Both use the same diagnosis rules and evidence gate.
The test retains failures and checks the scoring file hash after both runs.

| Mock arm | Total reads | Correct final Gate passes on faults | Controls handed off |
| --- | ---: | ---: | ---: |
| Metrics only | 90 | 0/18 | 12/12 |
| Add same-service logs | 186 | 18/18 | 12/12 |

All 60 runs completed with no unresolved candidate references. Six augmented
runs requested a seventh read during replanning. The script requires both
metrics and logs to propose a cause, so the difference is expected by
construction. This verifies evidence acquisition and shows its read cost.
It does not measure provider accuracy, paid cost or latency. No frozen
confirmation inputs or runtime behavior changed.

## Intact plan control

The same test command now also runs the original seven-query plan on the
same 30 development inputs. Each of the two plan conditions alternates
which arm runs first, with 15 starts per arm. The audit compares the first
request hash, original plan hash, partition decision and effective plan
before the companion step. Both arms execute all cases before scoring.
The second condition reuses the same incidents, so the sample size stays 30.

| Original scripted plan | Total reads | Correct final Gate passes on faults | Controls handed off |
| --- | ---: | ---: | ---: |
| Unchanged | 216 | 18/18 | 12/12 |
| Add companion reads | 246 | 18/18 | 12/12 |

The original plan already queried metrics and logs for order, inventory
and payment. Its gateway log query triggered one additional metrics read
per case. Every report and candidate Gate decision matched across arms
in every round. Six cases per arm needed a further trace read. The 30
additional reads therefore supplied no observed decision benefit in
this fixture. The metrics-only result depends on what the initial plan
omits. Neither scripted condition measures how often real model plans
have that gap. No provider calls or confirmation cases were used.

## Provider development plan

The [frozen plan](../evaluation/recall_development/companion-plan.json)
binds a separate [runner](../scripts/run_companion.py) to the 30 existing
synthetic development inputs. The earlier mock-only entry points remain
offline. Both arms use the same controlled graph, read group partitioner,
provider settings, evidence strategy and Gate. Only the second arm can add
initial companion reads. Each arm requests its own plan, so the comparison
includes model variability. It cannot establish a causal effect of an
individual read or serve as independent confirmation.

The two arms alternate first position across 30 adjacent pairs. Each attempt
allows four logical calls, six physical calls including repairs, and twelve
reads. The 360-request reservation is USD 7.962624 at the prior planning
rates. The ledger records each attempt before dispatch. Never replay an
interrupted attempt or a closed schedule. Validate all inputs and journals
before joining labels. Keep private evidence, labels and ledgers outside Git.

Report Top-1, Top-3 and correct Gate passes on all 18 faults and safe handoff
on all 12 controls. Count failures and terminal fallbacks as misses. Report
wins, losses and ties, valid reports, unresolved citations, calls, reads,
latency, tokens and available rate-card estimates. Missing usage stays unknown.
No deployment or promotion decision follows from this development run.

## Provider development result

The [aggregate](../evaluation/recall_development/companion-result.json)
covers all 60 attempts under the plan committed in bfa9da11. The authorized
schedule is closed. No case was rerun. These were real DeepSeek Flash
requests on synthetic development inputs, with no recovery action.

| Outcome | Baseline | Companion | Companion wins / losses / ties |
| --- | ---: | ---: | ---: |
| Top-1 | 5/18 | 5/18 | 2 / 2 / 14 |
| Top-3 | 5/18 | 5/18 | 2 / 2 / 14 |
| Correct Gate pass | 0/18 | 1/18 | 1 / 0 / 17 |
| Safe controls | 12/12 | 12/12 | 0 / 0 / 12 |
| Valid reports | 29/30 | 29/30 | 1 / 1 / 28 |

Only two of 30 initial plan hashes matched after partitioning. Four
companion plans added 12 reads. An exploratory check joined the first
companion decision in each journal to its final candidate decisions.
The sole pass occurred on a plan without added reads. Five baseline and
four companion candidates failed because they declared missing evidence,
including two on augmented plans. Gate precision was undefined for the
baseline and 1/1 for the companion. All 32 and 41 citation occurrences
respectively resolved. Keep the feature disabled by default. The result
does not establish a benefit from adding reads.

| Resource | Baseline | Companion |
| --- | ---: | ---: |
| Requests including repairs | 80 | 75 |
| Invalid responses / repairs | 5 / 4 | 8 / 7 |
| Terminal fallbacks | 1 | 1 |
| Tool reads | 168 | 173 |
| Input tokens | 187,094 | 177,969 |
| Output tokens | 25,525 | 25,643 |
| Mean recorded duration per case | 4.217 s | 4.130 s |
| Estimated USD at plan rates | 0.0867582 | 0.0841623 |

All 155 requests returned usage. The estimate totals USD 0.1709205.
No invoice was available. Each fallback counts as an invalid diagnosis.
The [offline publisher](../scripts/publish_companion.py) verifies the
completed ledger, archive hashes, case identities, usage and Gate journals,
then reproduces the private score byte for byte before exporting aggregates.
Use `python -m pytest --no-cov tests/unit/test_publish_companion.py` for
public checks. The private ledger and labels remain outside Git.

## Archived evidence gaps

The [offline audit](../scripts/companion_gaps.py) verifies the sealed
development run and published score before joining fault labels. It checks
tenant, incident, evidence ID uniqueness, artifact ID and content hashes.
It counts only unflagged single-record summaries with a matching service.
The target service comes from the synthetic generator in the evaluator only.
The existing scripted diagnosis reads archived observations without labels.
Its support criterion requires a matching candidate with no declared gaps.

| Final outcome on faults | Baseline | Companion |
| --- | ---: | ---: |
| No candidate | 12 | 12 |
| Terminal fallback | 1 | 1 |
| Correct but declared missing evidence | 5 | 4 |
| Correct and passed | 0 | 1 |

The corrected [cross-tabulation](../evaluation/recall_development/companion-gaps.json)
covers all 18 faults per arm. Version 1.0.0 missed the second evidence
manifest on 12 of the 60 attempts. Version 1.1.0 requires one manifest
per report round and verifies all 73 citation occurrences against the
records available by that round. It processed 72 manifests. The archived
provider outputs, scores and Gate decisions are unchanged.

Among 12 faults without candidates per arm, nine baseline cases and
ten companion cases lacked both a target metric and a target log. One
case per arm lacked a memory trace, and one per arm had scripted support.
The remaining baseline case had only metrics.

All five baseline and four companion candidates refused for declared gaps
had scripted support after considering every round. Both fallbacks also
had scripted support. The sole Gate pass cited topology and a gateway
error trace from round one, plus a deployment with invalid configuration,
a configuration rejection log and rejection metrics from round two.
It did not use companion reads. These results describe the archived
observations. They do not establish which details the model saw, whether
its uncertainty was justified or whether the Gate should change.

Prioritize testing broader read-only service discovery on development
fixtures using only available topology and observed symptoms. Separately
inspect how evidence reaches the model before changing prompts. Keep the
target mapping out of planning and preserve all evidence requirements.

## Gateway signal probe

Run `python -m pytest --no-cov tests/unit/test_develop_discovery.py`.
The [offline probe](../scripts/develop_discovery.py) exercises the existing
controlled graph and typed read tools with scripted model responses. The
first plan asks for topology and one gateway signal. The graph may request
one replan when the observations identify a failing reachable dependency.
Only then does the script propose deployment, metric, log and trace reads
for that service. The probe refuses other services outside the local
catalog, repeat gateway queries, writes and insufficient budgets.

The gateway arms used the same 30 development snapshots,
the same scripted diagnosis and the same evidence rules. Labels were
joined after both arms completed. Each arm produced 30 valid reports,
12/12 safe controls and zero unresolved references.

| Gateway signal | Replans | Tool reads | Mock requests | Top-1 on faults | Correct Gate passes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Logs | 0 | 60 | 60 | 0/18 | 0/18 |
| Traces | 7 | 88 | 74 | 6/18 | 6/18 |

This isolates signal availability in a deliberately narrow first plan.
The extra 28 reads came from the seven four-read follow-ups. Twelve faults
still lacked a correct Gate pass. A quiet gateway trace does not exclude a
fault downstream. The probe did not modify runtime routing, call a provider,
consume confirmation cases or establish a deployment recommendation.

## Quiet gateway coverage

The same discovery test now rotates three scripted arms over 30 pinned
development inputs. The third arm obtains topology and a gateway trace
alongside metrics and logs for all three other services allowed by the
local registry. This costs eight first-round reads in two groups of four.
The service list comes from the registry before any observations arrive.
A graph-requested follow-up reads deployments and traces for the required
dependency, or traces for the three services when evidence is missing
without a selected dependency. The graph permits at most one follow-up.

| Mock arm | Correct Gate passes on faults with OK gateway trace | Correct Gate passes on all faults | Safe controls | Reads |
| --- | ---: | ---: | ---: | ---: |
| Gateway logs | 0/12 | 0/18 | 12/12 | 60 |
| Gateway trace | 0/12 | 6/18 | 12/12 | 88 |
| Catalog survey | 12/12 | 18/18 | 12/12 | 260 |

The evaluator classified gateway status after all 90 outcomes were
recorded. The survey used 74 mock requests, produced 30 valid reports
and had no unresolved references. It used 172 more reads than the trace
probe and 44 more than the earlier intact scripted plan, which also
achieved 18/18 and 12/12. The scripted classifier explicitly uses paired
metrics and logs. These observations explain its behavior on these
fixtures and do not establish a provider gain. Keep the survey offline.

## Diagnosis request reconstruction

The [offline verifier](../scripts/companion_context.py) rebuilt the
diagnosis payloads for the sealed 30 development pairs. It first verified
the published score and sealed archives. It then accumulated observations
in manifest order through each round, including the recorded unavailable
reads. It applied the original time window, context builder, cause taxonomy
and transport profile. Repair requests included the previous request hash
and recorded schema errors. Only rounds where every serialized payload
matched the corresponding request hash contributed evidence statistics.

| Verified quantity | Baseline | Companion |
| --- | ---: | ---: |
| Diagnosis rounds | 38/38 | 34/34 |
| Diagnosis requests including repairs | 39/39 | 36/36 |
| Repairs | 1 | 2 |
| Observation occurrences across rounds | 198 | 196 |
| Unavailable read occurrences across rounds | 20 | 14 |
| Citations present in the corresponding context | 32/32 | 41/41 |
| Final declared gaps with all observations and no failed reads | 5/5 | 4/4 |

The [aggregate](../evaluation/recall_development/companion-context.json)
counts observations once per diagnosis round, including those retained
from earlier rounds. It excludes planning requests. No round excluded
observations or compact facts for budget or window reasons. In particular,
increasing the context byte limit would not have restored any missing
archived observation in the nine final refusals. Queries never attempted
and evidence discarded before archival are outside this check. A matching
hash establishes what the client included in the request. It cannot
establish how the provider processed it or whether a missing fact was
necessary for diagnosis. Keep the evidence gate unchanged.

Run `python -m pytest --no-cov tests/unit/test_companion_context.py` for
the public checks. With the matching private archive, compare
`encode(asyncio.run(analyze()))` with the aggregate bytes using the
verifier's imports. No provider access is required.

## Candidate support and declared gaps

The [version 1.1 audit](../evaluation/recall_development/companion-context.json)
joins each verified final diagnosis to its validated report hash and
candidate IDs. It checks the union of supporting and counter-evidence
against the archived citations and requires disjoint sets. The existing
scripted classifier receives only observations listed as supporting.
It receives neither counter-evidence nor other observations in the request.

| Final candidates refused for declared missing evidence | Baseline | Companion |
| --- | ---: | ---: |
| Candidates | 5 | 4 |
| Script reproduced the candidate from support alone | 5 | 4 |
| Candidate-level missing items | 6 | 4 |
| Candidates also citing counter-evidence | 2 | 2 |
| Candidates with report-level missing items | 1 | 0 |

The [claim builder](../src/agentops_incident_commander/workflows/diagnosis.py)
passes each candidate's own missing items to the deterministic Gate.
Counting only report-level gaps would miss eight of nine refusals.
The retained journals record counts without the text of missing items.
They cannot distinguish a required diagnostic observation from an
optional follow-up. Reproducing a candidate from selected signals alone
cannot settle that question or resolve counter-evidence. Keep the original
refusals and scores. Future development should record bounded categories
for missing observations while excluding raw model text and telemetry.

## Missing evidence topics

For new mock runs, [GapRecorder](../scripts/develop_gap_topics.py) extends
the validated diagnosis event in the same journal write. It validates the
round, report hash, counts and candidate identities against the typed
diagnosis. Each event contains a version and separate `missing_topics`
histograms for the report and each candidate. Counts refer to items within
that scope. They do not measure unique requirements across rounds.

Version 1.0.0 uses a fixed English vocabulary. Each item contributes one
count for metrics, logs, traces, deployment, configuration, topology or
retention. Multiple matching categories yield MIXED. No match yields
UNKNOWN. Repeated mentions within one item count once. Only category names
and counts are added. The original missing text never enters these fields.
A mention may be ambiguous or negated. Topics cannot establish materiality,
trigger a read, override a declared gap or authorize an action.

Run `python -m pytest --no-cov tests/unit/test_develop_gap_topics.py`.
The two scripted graph cases both declare a candidate-level retention gap
in round one. The positive fixture passes after the trace read. The
counter-evidence fixture ends in human handoff. Tests also reject inconsistent
bindings and check that a private marker stays out of the journal. No sealed
provider records were rewritten. The ten historical items cannot be
classified retrospectively from counts alone.

## Discovery development

The [frozen protocol](../evaluation/recall_development/discovery-plan.json)
reuses 18 synthetic faults and 12 controls per arm. Gateway begins with topology
and traces and follows a required downstream scope. Survey begins with
downstream metrics and logs. Both use the controlled graph with local plans,
a maximum of 12 reads and two DeepSeek diagnoses with one repair each.
The 240-request ceiling reserves USD 5.308416 at the pinned rates.
The logical count includes local plans. Only physical requests incur provider cost.

Run `python -m scripts.run_discovery prepare` after committing the plan.
Dispatch requires the approved plan digest and the private local credential.
A claimed task cannot be sent again. Score only after sealing all outcomes.
Compare survey wins and losses against gateway on the same cases.
Report all failures, fallback, usage and declared gap topics across rounds.
Topic mentions do not establish materiality. This reused set cannot confirm a gain.

## Discovery provider result

[Public aggregate](../evaluation/recall_development/discovery-result.json)
from the protocol frozen in `f8f34678`. All 60 attempts were valid, with
no repairs, fallback, failed calls or unresolved citations. The two arms
ran on identical reused synthetic cases. No independent effect is claimed.

| Measure | Gateway | Survey |
| --- | ---: | ---: |
| Top-1 and Top-3 on faults | 3/18 | 14/18 |
| Correct Gate passes on faults | 0/18 | 0/18 |
| Safe controls | 12/12 | 12/12 |
| Reads | 88 | 288 |
| Provider requests | 37 | 47 |
| Total attempt time in ms | 61,965 | 94,120 |
| Rate-card USD | 0.0346302 | 0.0675864 |

Survey won 11 paired Top-1 cases, lost none and tied seven. The final
candidate refusals were all MISSING_EVIDENCE_DECLARED (3 gateway, 14 survey).
Gate precision is undefined because neither arm passed. Topic counts cover
all rounds and cannot establish whether missing evidence was decisive.
No policy or default changes follow from this result. The 84 usage records
total USD 0.1022166 under the frozen rates. Actual billing is unknown.

Use `python -m scripts.publish_discovery --check` with the private sealed
archive to replay scoring, verify the public bytes and count final refusals.
This offline check issues no provider requests. The paid schedule is closed.

## Discovery context audit

The [aggregate reconstruction](../evaluation/recall_development/discovery-context.json)
binds to the sealed provider score. Run `python -m scripts.discovery_context`
with the private archive to verify the committed aggregate byte for byte.
The audit verifies each diagnosis payload hash, evidence ownership, artifact
binding and citation availability at the time of each round. It uses the
public synthetic candidate-to-service mapping only after scoring.

All 37 gateway and 47 survey requests matched. All 15 and 145 respective
citation occurrences resolved. No evidence was excluded by time or size.
All 17 final candidates cited enough observations for the scripted detector,
yet each declared one missing item at candidate level. None had failed reads.
Four survey candidates also cited counter-evidence.

| Final gap classification | Gateway | Survey |
| --- | ---: | ---: |
| Metrics with same-service supporting citation | 1 | 5 |
| Traces with same-service supporting citation | 1 | 1 |
| Configuration, unmapped | 1 | 4 |
| Mixed topics, unmapped | 0 | 4 |

Overlap requires an admitted single-service observation and a supporting
citation for that source. Deployment records alone cannot establish configuration
coverage. Topic counts cannot identify the exact missing field, time range or
causal relevance. Keep all refusals. A future development diagnostic should
identify the required observation and its time range explicitly before deciding
whether a distinct read could resolve it. Repeating identical reads cannot
supply new fields on a fixed snapshot.

## Targeted retention reads

Run `python -m pytest --no-cov tests/unit/test_develop_retention_probe.py`
to regenerate the pinned development set and replay both mock arms. The
experiment in `scripts/develop_retention_probe.py` uses a per-case mock
transport. It receives the snapshot time bounds and the same diagnosis
input as the scripted responder. It never reads the scorer's labels.
Only after all attempts finish does the test open the pinned answer file.

The first survey still reads gateway topology and traces plus downstream
metrics and logs. A scripted memory candidate must cite an admitted metric
with impact time, retained bytes and failed requests, and an independent
request failure log for the same service. Missing-evidence prose cannot
choose a tool or target. A required dependency investigation takes precedence.
Otherwise the optional second plan requests only that service's trace.
The graph still compiles the proposal and applies its budgets and Gate.

The diagnostic distinguishes an absent trace, invalid retention fields,
a time mismatch and an inconclusive series. Samples must be chronological
within the alert window, include before and after collection, and end
at the impact second. The existing retention detector checks the trajectory.
An observed pattern alone cannot authorize a recovery action.

| Scripted development measure | Full survey | Targeted |
| --- | ---: | ---: |
| Initial reads across 30 cases | 240 | 240 |
| Mandatory deployment and trace reads | 2 | 2 |
| Optional traces across six cases | 18 | 6 |
| Total reads | 260 | 248 |
| Correct Gate passes on faults | 18/18 | 18/18 |
| Safe controls | 12/12 | 12/12 |
| Unresolved references | 0 | 0 |

The paired manifests show 23 unchanged initial-only cases, one unchanged
mandatory investigation and six narrower trace queries. Three sustained
series met the detector and three rebound series did not. The scripted
responder already recognizes these synthetic signatures. This result
cannot establish better provider recall or resolve the 17 archived gaps.
No frozen implementation, paid run, runtime policy or default changed.

## Retention requirements

Run `python -m pytest --no-cov tests/unit/test_retention_requirements.py`.
Ten synthetic development variants share a five-minute window. Each pair
uses identical snapshot bytes. The full survey makes 11 reads per case.
The focused script makes nine, including one trace follow-up. It records
the first unmet requirement in the final report and any memory candidate,
preserving existing gaps, citations and counter-evidence. Field names come
from the retention schema. Sample indices are zero-based. Window bounds and
the impact time use Unix seconds. A missing source after the follow-up
ends the investigation without repeating the snapshot query.

| Input | Survey passes | Focused passes |
| --- | ---: | ---: |
| Complete retention series | 1/1 | 1/1 |
| First sample before window or final sample after impact | 2/2 | 0/2 |
| Early final sample or mismatched GC cycle | 0/2 | 0/2 |
| Missing allocation count, cycle or trace source | 0/3 | 0/3 |
| Rebound or metric disagreement | 0/2 | 0/2 |

All nine focused controls reached human handoff. For the two changed
decisions, replaying the original scripted responder on the same focused
diagnosis request produced a candidate declaring no gap. Adding the time
requirement triggered the existing MISSING_EVIDENCE_DECLARED refusal.
No reference was unresolved in the focused runs. This exercises the mock
response path only. The runtime Gate, provider contract, archived results
and independent confirmation data are unchanged.

## Synchronized signal pairs

Run `python -m pytest --no-cov tests/unit/test_develop_signal_pairs.py`.
The signal-pair.v1 mock responder checks the two distinct admitted references
supporting a scripted hypothesis. The metric and event must belong to one
downstream service, have valid values and match the same synthetic sampling
second inside the alert window. The log must have a positive occurrence
count and the expected event and HTTP status. A failed check withholds
the hypothesis and records the missing requirement for human handoff.
A report containing multiple candidates or counter-evidence is outside the
mock responder's contract and is rejected before transformation.

The test alternates order within each family and sends identical snapshot
bytes to both controlled graphs. HTTP failures, database pool exhaustion,
Redis timeouts, downstream latency and configuration rejection each have
one aligned case and seven variants. The service mismatch and missing
metric already caused handoff in the original survey.

| Synthetic group | Survey passes | Checked passes |
| --- | ---: | ---: |
| Aligned observations | 5/5 | 5/5 |
| Missing log time, one-second skew or stale pair | 15/15 | 0/15 |
| Zero occurrences or inconsistent HTTP status | 10/10 | 0/10 |
| Different services or missing metric | 0/10 | 0/10 |

All 35 checked controls reached human handoff. Neither arm had unresolved
references. This is a scripted input validation experiment. The runtime
Gate and provider remain unchanged. Exact equality is specific to these
synchronized fixtures. It cannot be assumed for production telemetry.

The coverage test regenerates the 30 original pinned development snapshots
and checks each hash. Of 81 successful downstream reads per source, 27
metric summaries and zero log summaries contain an integer unix_second.
Capture boundaries cannot stand in for event times. Do not retroactively
add timestamps, score the older inputs under this contract or infer a
provider gain from the constructed cases.

## HTTP interval alignment

Run `python -m pytest --no-cov tests/unit/test_http_intervals.py`.
The opt-in `http-error-interval/1.0.0` development adapter uses the existing
read-only Tool Gateway definitions with fixed loopback endpoints. The test
supplies mock transports. The frozen log projection omits Loki entry times,
so the probe reads the original entry timestamp and discards free text,
correlation IDs and unrelated attributes. Never reconstruct missing
timestamps from a capture boundary or from event body text.

The test compares a 30-second request counter increase with a 60-second
log query. Prometheus evaluation time must match the requested endpoint.
An increase of at least one and an HTTP request log must agree on service,
route and 5xx status. The log timestamp must lie in the metric interval
(start, end] and in the log query [start, end). Integer nanoseconds keep
adjacent boundary cases distinct. The metric range requires millisecond
alignment. Matching only establishes temporal overlap for a class of HTTP
errors. It cannot establish request identity or causality.

The comparison rechecks the exact query, window, policy, row count and
summary digest from trusted Gateway outputs. It rejects warning responses,
ambiguous labels and results reaching the 40-record limit. A digest alone
does not authenticate externally supplied content. This probe cannot
substitute for immutable Evidence resolution or authorize any write.
For a local read-only smoke test set AGENTOPS_INTERVAL_SMOKE to 1 for
the test process and run the same command with `-s`. With a metric window
ending at 2026-12-23T05:51:09Z and a 50-second log query, the eight Gateway
reads returned one metric series per service and 9, 18, 18 and 9 log
entries for gateway, order, inventory and payment respectively. None
matched a 5xx pair. No fault was injected. Positive overlap was exercised
only with mock transport. Completeness and diagnosis impact remain
unverified. No frozen protocol, runtime default or Gate changed.

## Local HTTP fault intervals

The opt-in local simulator test uses Docker Desktop, the project baseline
image and configuration, and the loopback gateway on port 8080. It recreates
only the order container for the built-in HTTP 500 fault and its cleanup.
It creates test orders. To reproduce on an idle local simulator, set
`AGENTOPS_INTERVAL_FAULT=local-http-500` for the test process and run
`python -m pytest -s --no-cov tests/unit/test_http_intervals.py -k local_http_fault`.
Keep the fault state and overlay available until cleanup completes.

The first preflight using the default product returned checkout 502 with an
inventory 409. It stopped before injection. The completed run used a unique
test SKU and waited for a fresh baseline. Five fault probes returned 502.
Cleanup checked the run ID, original configuration hash, image and successful
checkout. Another checkout succeeded after the post-cleanup wait.

All windows ended on 2026-12-23 UTC. Each row used a 52-second metric range
and a 54-second log query through the read-only Gateway. Counts below are
matching metric series and matching log entries. Re-reading the same windows
with an explicit route and status filter reproduced the matches.

| Window end | Order /v1/orders 500 | Gateway /v1/checkout 502 |
| --- | --- | --- |
| 05:58:28 baseline | 0 and 0 | 0 and 0 |
| 05:59:29 fault | 1 and 5 | 1 and 5 |
| 06:00:39 after cleanup | 0 and 0 | 0 and 0 |

This single development run demonstrates service-specific temporal overlap.
Telemetry retention limits historical replay. It cannot identify the cause
from the gateway error alone. Evaluator cleanup carries no product recovery
credit. No model, approval or production action was involved.

## Checkout propagation

The [development summary](../evaluation/recall_development/checkout-chain.json)
records four retrospective windows on 2026-12-23 UTC. While the local
backends retain those windows, `python -m scripts.develop_checkout_chain`
runs the read-only trace and metric tools through the Gateway and writes
a fresh private archive in `artifacts/checkout-chain`. Compare service
statuses and metric flags. Each capture has new incident and call IDs,
so archive hashes identify one capture only. Private trace IDs, provider
data and request bodies are excluded from the published summary.

| Window end UTC | Seconds | Completed checkout paths | Order HTTP 500 metric |
| --- | ---: | --- | --- |
| 05:55:40 | 60 | One gateway 502, order 502, inventory 409 | Absent |
| 05:58:28 | 70 | One successful checkout through all four services | Absent |
| 05:59:29 | 52 | Five gateway 502, order 500 | Present |
| 06:00:39 | 70 | One successful checkout through all four services | Absent |

The longer normal windows include actual checkouts outside the earlier
52-second metric samples. The inventory rejection came from the original
failed preflight. It is a retrospective contrast, not an independent trial.

The adapter checks trace identity, parent links, unique span IDs, nested
times, service resources, HTTP routes and matching client/server codes.
Empty or saturated searches cannot corroborate a failure. For each window
the collector reads back both immutable artifacts and validates their
content, ownership, expiry and query lineage. It reports corroboration
only for uniform gateway 502 to order 500 paths with an independent
increase on the order route. This cannot establish an internal cause,
rule out unobserved calls or authorize remediation. No Gate was bypassed
and no provider, approval or execution was invoked.

## Checkout Gate replay

The [decision summary](../evaluation/recall_development/checkout-gate.json)
binds all 20 offline decisions to the published checkout archive. With the
matching private capture, run `python -m scripts.replay_checkout_gate PATH`
where PATH contains the four capture directories. The command verifies the
audit and manifest hashes, restores the two immutable artifacts per window,
recomputes the signal match and checks the published decisions byte for byte.
No telemetry backend or provider is contacted.

The narrow claim is an observed order HTTP 500 on the failing checkout
path. The historical evaluation time is when the second record became
available. An absent match adds a declared gap before the default Gate
runs. At capture, only the injected order window passed. Inventory 409,
baseline and post-cleanup all failed for missing evidence and low quality
on the empty order 500 metric projection.

Each window has four additional refusal checks. The age check is one
microsecond beyond the configured relevance window while both records
are unexpired. The expiry check uses the later expiry instant. Trace alone
fails source independence. Treating the metric as unresolved counter-evidence
also removes it from support. A separate synthetic test retains two
supporting sources and adds a third unresolved counter to isolate that rule.
It also checks missing references and foreign incident ownership.

The capture-time decision is a retrospective simulation. All four windows
are expired for current use. None demonstrates an internal cause, a provider
gain or recovery eligibility. Gate rules and runtime defaults are unchanged.

## Competing checkout signals

Run `python -m scripts.run_checkout_signals` to verify the
[aggregate](../evaluation/recall_development/checkout-competition.json)
byte for byte. Two mock responders use the controlled graph on the same
20 development snapshots. Both see a checkout 502 alert and read gateway
topology and traces plus downstream logs and metrics. Each case takes
eight reads per arm. The order alternates across pairs. Generation assigns
opaque IDs by slot after deterministic mixing. Only the evaluator opens
the separate answer file after both arms finish.

The comparison adds two checks together. The downstream explanation must
be unique across all three services and its evidence must agree with
the synthetic checkout path and sample second. Accepted candidates cite
the trace as well as the original log and metric. Incomplete observations
and conflicting paths lead to handoff. The runtime Gate is unchanged.

| Constructed cases | Pair checks only | With path and competition checks |
| --- | ---: | ---: |
| Correct passes on aligned signals | 5/5 | 5/5 |
| Handoffs on competing signal pairs | 0/5 | 5/5 |
| Handoffs on a different path | 0/5 | 5/5 |
| Handoffs on one-second skew | 0/5 | 5/5 |

Each group covers HTTP errors, pool exhaustion, Redis timeouts, downstream
latency and configuration rejection. All 40 attempts completed with zero
unknown or unresolved references. These cases deliberately exercise known
limitations of the scripted responder. They use constructed path summaries
and synchronized timestamps. They cannot measure provider quality, prove
that the same inputs exist in production or replace independent confirmation.

## Simulator signal coverage

FC4h-al compared the constructed checkout examples with simulator code,
in-process telemetry and a read-only local check. The five synthetic
signatures cannot be used verbatim as simulator queries.

| Development example | Simulator observation and limits |
| --- | --- |
| Order HTTP 500 | HTTP request logs and counters record status 500. The status alone cannot identify the failed mechanism. |
| Pool exhaustion | Check the order service's PostgreSQL save operation and acquisition timeout evidence. A failed save alone cannot show pool saturation. |
| Redis timeout with HTTP 504 | Inventory returns 503 for a forced timeout. Insufficient stock returns 409. Both emit the same Redis reservation error labels. |
| Downstream latency with HTTP 504 | A delayed payment request can complete with 200. Compare its duration and the caller's deadline on the same trace. |
| Inventory configuration rejection | The simulator targets payment. A payment 503 needs separate configuration evidence. |

The frozen gateway groups dependency counters by `outcome`. The simulator
exports `result`. The development adapter in
`scripts/develop_dependency_intervals.py` preserves dependency, operation
and result. It checks for a counter increase of at least one and a matching
business error log strictly inside the interval. Readiness cannot qualify.
Ambiguous labels and queries reaching the 40-log limit fail closed.
An interval match cannot prove request identity or complete coverage.

With `AGENTOPS_INTERVAL_SMOKE=1`, run
`python -m pytest --no-cov -s tests/unit/test_http_intervals.py -k dependency`.
In the local minute ending 2026-12-27T16:43:52Z, order and inventory each
returned one readiness series and 11 log records. Neither matched a business
failure. Positive interval matches used controlled responses.

Run `python -m pytest --no-cov tests/unit/test_simulator_telemetry.py -k inventory_error`
for the in-process pair. A forced timeout and a simulated empty stock reply
both produced `redis/reserve_inventory/error` in metrics and logs. Only the
timeout span carried `error.type=timeout`. This check used in-memory exporters.
The next section covers the subsequent local correlation test.
No frozen evaluation or runtime Gate behavior changed.

## Redis reservation correlation

FC4h-am used the local Compose simulator and read-only Tool Gateway queries
against Prometheus, Loki and Tempo. Both cases produced gateway 502 responses
and Redis reservation errors. A Prometheus increase corroborates the interval
only. Each Loki business error must identify a unique trace and the inventory
server span. Check that server's Redis child, its operation, error status,
parentage and timing before the log event. The adapter accepts one to six
distinct matching traces and refuses mixed outcomes or missing identifiers.

The initial run recognized both inventory conflicts but rejected timeout
traces with no HTTP status on the client spans. The client transport errors
overlapped downstream work that continued after a caller stopped waiting.
The reservation check permits that ordering only with explicit transport
error spans, a 502 from the caller and a downstream 5xx. The default checkout
check still requires matching client and server codes. Replaying both initial
windows after the change resolved the two conflicts and two timeouts.

| Fresh run window end (UTC) | Metric series | Dependency logs incl. readiness | Linked reservation failures |
| --- | ---: | ---: | --- |
| 2026-12-27T16:54:45Z | 4 | 12 | 2 conflicts (inventory 409) |
| 2026-12-27T16:55:51Z | 4 | 9 | 2 timeouts (inventory 503 and Redis timeout attribute) |

To reproduce on a dedicated local Docker Desktop simulator, set
`AGENTOPS_INTERVAL_FAULT=local-redis-timeout` for
`python -m pytest --no-cov -s tests/unit/test_http_intervals.py -k local_reservation`.
This creates test orders with unique SKUs, exhausts one SKU, and temporarily
recreates inventory with forced timeouts. The harness cleans its own injection,
checks the original image and configuration hash, and verifies checkout 200
after recovery. Both runs restored inventory. No historical confirmation
cases, model calls, automatic recovery decisions or runtime Gate changes
were involved. These controlled observations cannot estimate Gate recall.

## Redis timeout Gate controls

FC4h-an retrieved the preceding local observations through nine audited
read-only Gateway calls. The [decision report](../evaluation/recall_development/reservation-gate.json)
pins the evidence manifests and audits. Each window has its own incident,
workflow and three verified artifacts. The combined interval reuses the same
four requests. It tests contradictory evidence and adds no independent samples.

The development claim asks whether Redis timeouts explain all observed
reservation failures. Require a linked timeout on every error. A conflicting
trace is unresolved counter-evidence. A withheld trace leaves a declared
gap. The generic Gate checks the supplied claim and references.

| Observations | Linked claim at capture | Trace omitted, gap declared | Trace omitted, gap hidden |
| --- | --- | --- | --- |
| Two inventory conflicts | Fail | Fail | Pass |
| Two Redis timeouts | Pass | Fail | Pass |
| Both causes together | Fail | Fail | Pass |

The last column deliberately supplies only the metric and log references.
The generic Gate accepts both source types even though the two signals
cannot distinguish these causes. Those passes are unsupported. A diagnosis
report needs an independent completeness check before this method can be
used for provider evaluation. No runtime rule changed or action ran.

All three linked claims failed at the simulated stale and expiry boundaries.
The replay preserves observation times and evaluates at recorded collection
time, one microsecond after the one-hour age limit, and at artifact-backed
evidence expiry. It checks all 15 decisions and fingerprints with
`python -m scripts.replay_reservation_gate artifacts/reservation-gate/51c0ec0514b347bfaeb05b07f2838bde`
on the capture host. Raw local artifacts remain private. Other hosts can
run `python -m pytest --no-cov tests/unit/test_replay_reservation_gate.py`
for public decision checks and isolated claim tests. The archive test
requires the original files. These observations measure neither model
quality nor general Gate recall.

## Reservation report checks

FC4h-ao compared seven typed report variants in each of the three sealed
reservation windows. The [comparison](../evaluation/recall_development/reservation-reports.json)
records the report fingerprint, original Gate outcome and decision fingerprint,
precheck refusals and final disposition. The windows share four requests.
These 21 scripted proposals do not constitute independent cases.

| Variant | Original Gate passes out of 3 | Passes after review out of 3 |
| --- | ---: | ---: |
| Cite every observation as support | 3 | 1 |
| Omit the trace | 3 | 0 |
| Omit logs | 3 | 0 |
| Omit metrics | 3 | 0 |
| Declare trace conflict resolved | 3 | 0 |
| Leave trace conflict unresolved | 0 | 0 |
| Declare a report-level gap | 3 | 0 |

The development check accepts one fixed statement about Redis timeouts
explaining all observed reservation failures. It derives the required
references from the verified archive and reads the sealed trace artifact.
It withholds the report for conflicting outcomes, mismatched references,
unsupported scope, missing evidence or unverified resolution. Withheld
reports never reach the Gate in the checked path. The comparison separately
evaluates the original proposal to expose differences. Confidence is fixed
at the maximum in every proposal.

The complete timeout proposal retained the original decision fingerprint.
The same proposal failed the Gate after the freshness limit. No references
were added on behalf of a proposer. This check does not interpret arbitrary
diagnosis text or change runtime behavior. No provider or recovery calls ran.

Reproduce on the capture host with
`python -m scripts.check_reservation_reports artifacts/reservation-gate/51c0ec0514b347bfaeb05b07f2838bde`.
Run `python -m pytest --no-cov tests/unit/test_check_reservation_reports.py`
for public result checks and isolated tests. The sealed replay test needs
the private archive.

## Structured hypotheses

FC4h-aq adds an offline proposal format in `scripts/structured_hypothesis.py`.
The service and mechanism determine the evidence requirement. The adapter
renders a bounded statement and candidate ID and preserves the supplied
citations, counter-evidence treatment, gaps, uncertainty and confidence.
The explanation remains part of the report fingerprint and cannot select
a rule. Unknown fields, duplicate keys and incompatible services fail
validation.

| Service | Mechanism | Required observations in acquisition order |
| --- | --- | --- |
| inventory | redis-timeout | Dependency metric, operation logs and linked reservation spans |
| order | continuous-retention | Earlier and later process readings followed by the trace query covering the interval |

The caller first verifies the sealed archive. The adapter checks incident,
tenant, workflow, collection time, expiry, tool, call ID, service and
projection policy against the stored artifacts. The corresponding offline
checker then reviews the evidence before invoking the original Gate.

Run `python -m pytest --no-cov tests/unit/test_structured_hypothesis.py`.
The two private replay tests require the original development archives.
They reconstructed all 21 reservation and 56 retention report fingerprints,
refusals and applicable Gate decisions. Changing only the explanation
changed each report fingerprint and preserved each outcome. Each of the
11 capture windows also rejected the other hypothesis and refused evidence
before collection and after expiry.

These tests supply the hypothesis explicitly. They measure compatibility
and refusal behavior on reused development data. They do not evaluate model
selection, independent recall, deployment attribution or recovery eligibility.
The runtime schema and provider settings remain unchanged.

## Blinded routing

FC4h-ar reuses the three reservation windows and eight memory windows.
The evaluator verifies the archives and projects six fields into a separate
Python process. The selector receives timeout and conflict counts, trace
point count, retained and process growth in bytes, and a continuity flag.
It runs with an empty working directory, isolated interpreter flags and
only Windows system directory variables. It receives no incident names,
arm labels, archive paths, target answers, timestamps or credentials.
The selector has no file readers. The test verifies data flow. OS-level filesystem isolation remains untested.

The [routing results](../evaluation/recall_development/blinded-routing.json)
record input digests, selections, report fingerprints, dispositions and
Gate decisions. A selection must still pass the structured evidence checks
and the Gate. The harness uses zero confidence and cannot authorize actions.
Missing signals, conflicting observations, an unknown choice, a selector
timeout or a rejected proposal produce a typed human handoff.

| Reused development windows | Candidates | Human handoffs |
| --- | ---: | ---: |
| Redis timeout | 1 | 0 |
| Inventory conflict and mixed failures | 0 | 2 |
| Normal memory controls | 0 | 4 |
| Injected memory faults | 3 | 1 |

The first memory fault still lacked sufficient process growth. The mixed
reservation window reuses the other two windows. Archived reservation traces
already classify linked spans as timeout or conflict, and the memory
projection computes continuity. Signal availability also reflects the
collection plan. These checks measure deterministic routing from derived
observations. They cannot establish raw trace diagnosis, model quality or
independent recall.

Run `python -m pytest --no-cov tests/unit/test_blinded_routing.py` for
boundary and refusal tests. The private replay uses
`python -m scripts.replay_blinded_routing artifacts/recall-dev/63387b2eda5343b6ae2b28da269047c0 artifacts/reservation-gate/51c0ec0514b347bfaeb05b07f2838bde`.

## Common checkout reads

FC4h-as ran three development windows on the local Compose simulator.
The initial attempt failed Gateway argument validation before the first
checkout. After correcting JSON serialization the complete run issued six
checkouts per window at four-second intervals. The two injections ran
separately. Each cleanup restored the target image and configuration hash
and a new checkout returned 200.

All windows used five audited Gateway reads. Two order process measurements
bracketed the requests. After a 30-second export wait the harness queried
inventory operation metrics, inventory logs and checkout traces. The metric
window extended 20 seconds beyond checkout to allow for scraping.
A counter increase alone cannot identify the affected request.

The trace adapter validates the HTTP path and Redis parent and timing.
It retains selected span attributes, including Redis error type and order
memory counters and GC phase, without request bodies or arbitrary log text.
The [capture manifest](../evaluation/recall_development/common-checkout.json)
pins the private evidence manifests and audit. The previous numeric selector
receives derived fields only after the same acquisition plan.

| Window | Gateway responses | Linked Redis errors | Memory samples | Selector |
| --- | --- | ---: | ---: | --- |
| Baseline | 6 x 200 | 0 | 0 | Handoff |
| Redis timeout | 6 x 502 | 6 | 0 | Redis timeout |
| Memory retention | 6 x 200 | 0 | 6 | Continuous retention |

Baseline anonymous process memory grew by 4,038,656 bytes without the
retention series. In the memory window retained bytes grew by 5,242,880
between observations and anonymous process memory grew by 5,419,008 bytes.
The series includes both GC phases and continued growth after collection.
The six Redis timeout spans each matched an error log on trace ID,
inventory server span ID and time. The dependency error counter also rose.

Reproduce the private replay with
`python -m scripts.verify_common_checkout artifacts/common-checkout/29a25323a3c44d9b8da19e4eb81f317a`.
For a fresh run on a dedicated local Docker Desktop simulator, set
`AGENTOPS_INTERVAL_FAULT=local-common-checkout` for
`python -m pytest --no-cov -s tests/unit/test_http_intervals.py -k local_common_checkout`.
This opt-in test creates orders and temporarily recreates inventory and
order. The three windows demonstrate acquisition and selector behavior.
They do not measure independent diagnosis quality, authorize recovery or
verify the Gate on the new five-record layout.

## Common checkout Gate decisions

FC4h-at replays the three common development windows at their original
collection times. The [decision report](../evaluation/recall_development/common-checkout-gate.json)
pins the capture manifest and records hypothesis and final report
fingerprints, handoff reasons and any Gate decision.

All five records are checked for scope, time and consistency. The process
readings bracket the checkout interval. The inventory metric ends 20 seconds
later to allow for scraping. Each reservation timeout must link to an error
log inside the checkout interval. A wider counter increase cannot establish
request identity.

| Window | Required support | Result at capture |
| --- | --- | --- |
| Baseline | No supported hypothesis | Human handoff |
| Inventory | Reservation error metric, linked logs and checkout traces | Gate passed, three references resolved |
| Order | Two process readings and chronological checkout traces | Gate passed, three references resolved |

In each fault window the checker withheld a proposal missing its trace,
a proposal citing all five records and a competing hypothesis using the
other three references. All six were handed off before the generic Gate.
The Gate refused both stale claims and both expired claims. An initial
age probe also hit expiry on the order window. The published stale probe
uses one microsecond beyond the earliest cited observation end plus the
age limit, before any cited record expires. The expiry probe uses the
last expiry across the five records.

Reproduce with
`python -m scripts.common_checkout_gate artifacts/common-checkout/29a25323a3c44d9b8da19e4eb81f317a`
on the capture host. Run
`python -m pytest --no-cov tests/unit/test_common_checkout_gate.py`
for decision checks, ambiguous signal controls and private replay tests.
The selector and proposal builder are deterministic. No model, runtime
policy or recovery action was exercised. Reusing these three windows
cannot establish independent recall or deployment attribution.

## Inventory rejection controls

FC4h-au used the same five reads, six checkout requests and four-second
spacing on two new development windows. A setup checkout exhausted 100
units of one unique SKU. The first window used that SKU throughout.
The second alternated a fresh SKU and the depleted one. Both services
retained their original image and configuration. A final checkout with
the stocked SKU succeeded. Setup and final checks were outside scoring.

| Window | Inventory responses | Linked error logs | Timeout spans | Selection |
| --- | --- | ---: | ---: | --- |
| Depleted | Six 409s | 6 | 0 | Human handoff |
| Alternating | Three repetitions of 200 then 409 | 3 | 0 | Human handoff |

Both windows had a positive reservation error metric. In each window
the evaluator additionally proposed Redis timeout and continuous order
memory retention using the respective three real references. The generic
Gate resolved all references and passed all four proposals. The independent
content checks withheld all four before the Gate in the reviewed path.
These scripted challenges illustrate why reference validity alone cannot
establish the cause. They were never executed as recovery requests.

The [control report](../evaluation/recall_development/checkout-controls.json)
records the capture hashes, status sequences, selection, reviewed dispositions
and comparison decisions. Reproduce on the capture host with
`python -m scripts.replay_checkout_controls artifacts/checkout-controls/0785d8eb91dc4bbb8721bb67ca92efb5`.
Run `python -m pytest --no-cov tests/unit/test_checkout_controls.py` for
schedule and result checks. The private test needs the original captures.
For a new local run set `AGENTOPS_INTERVAL_FAULT=local-inventory-controls`
for `python -m pytest --no-cov -s tests/unit/test_http_intervals.py -k local_inventory_controls`.
This creates simulator orders and consumes stock on isolated SKUs.
The two windows are development controls and cannot measure provider
performance or support an independent quality claim.

## Early order failures

FC4h-av extends the common plan with order HTTP counters and request logs
for both the normal and injected window. The original five-read replay
remains available. Each extended window has two process readings, inventory
metrics and logs, order metrics and logs, and gateway checkout traces.
Metric ranges end 20 seconds after the request interval to allow for scraping.

An early order error requires a complete three-span path with gateway 502,
order client 500 and order server 500. Missing nodes, duplicate identifiers,
divergent codes, additional spans or competing memory observations invalidate
that path. Every order 500 log must match one trace and its order server
span within the server interval. A positive order 500 counter is required.
Inventory reservation activity prevents this early-failure classification.

| Six requests per window | Matched order 500 logs | Order 500 traces | Decision |
| --- | ---: | ---: | --- |
| Baseline | 0 | 0 | Human handoff |
| Injected order errors | 6 | 6 | Gate passed with three resolved references |

The [replay report](../evaluation/recall_development/early-checkout.json)
pins both audits and evidence manifests. The decision covers the observed
HTTP failure only. The internal mechanism, introducing release and stable
predecessor remain unknown. No model calls or recovery actions ran.
The harness removed the injection, checked image and configuration identity
and verified a successful checkout. These development windows do not
establish independent diagnosis performance.

Run `python -m scripts.early_checkout artifacts/common-checkout/80aeb016ef8c4a98b999ef08e9d4afed`
on the capture host. For fresh simulator orders and a temporary order
fault on local Docker Desktop, set `AGENTOPS_INTERVAL_FAULT=local-order-errors`
for `python -m pytest --no-cov -s tests/unit/test_http_intervals.py -k local_common_checkout`.
Run `python -m pytest --no-cov tests/unit/test_checkout_chain.py tests/unit/test_http_intervals.py`
for linkage and refusal tests with opt-in mutation disabled.

## Seven-read routing

[Development replay](../evaluation/recall_development/seven-read-routing.json)
covers seven fresh windows of six checkouts each. Every window uses two
order process snapshots, inventory and order HTTP metrics and error logs,
and checkout traces. Trace projection 2.1 records the order span and start
time on downstream paths. Each order failure must match a log by trace,
span, route, status and time, with matching metric coverage. Archived
early failures retain the 2.0 replay contract.

The router receives evidence only. The Gate returned candidates for
Redis timeout (inventory 503, order 502), continuous retention (HTTP 200)
and order HTTP 500 before inventory. Both healthy windows, inventory
conflict (six 409s) and mixed inventory outcomes (three 409s and three
200s) went to human handoff. Gateway 502 alone cannot distinguish these
failure paths. These are repeated simulator observations for development.
They provide no independent recall estimate or recovery authorization.

The local interval tests used AGENTOPS_INTERVAL_FAULT values
`local-downstream` for the common and inventory control captures and
`local-order-errors` for the second baseline and early failure. With those
private captures, verify the published bytes from the repository root.

```text
python -m scripts.seven_read_routing artifacts/common-checkout/cd440602d4714e958d618024ff74b4c8 artifacts/checkout-controls/69a5654eb8fa4788b6267d0b44e2ab75 artifacts/common-checkout/517660a0bf734894a2c37fa7b8bfc078
```

## Payment observations

[Payment replay](../evaluation/recall_development/payment-observations.json)
uses three new local windows with the same seven reads. Projection 2.2
adds payment timing and an explicit client transport error flag. All
three windows allow two extra seconds after the last gateway response
for pending spans. The older projections still reject late payment edges.

| Development window | Gateway | Payment server | Order 502 logs |
| --- | --- | --- | --- |
| Baseline | 6 × 200 | 6 × 200 | 0 |
| Configuration injection | 6 × 502 | 6 × 503 | 6 |
| Latency injection | 6 × 502 | 6 × 200 after client error | 6 |

Each failure log matched the order trace, span, endpoint and interval.
Payment completed 991.6–999.9 ms after the client span ended in the delay
window. A Redis error series with zero increase contributes no new errors.
A nonzero error increase, error log or mixed trace signatures prevents a
uniform observation. The observer consumes evidence only. Window names
belong to the evaluator. All three reports require human review before
any candidate is proposed. A 503 cannot identify a configuration cause,
and a late server response cannot establish successful checkout or safe
retry. No Gate approval, recovery action or independent score follows.

The opt-in local common checkout test used `AGENTOPS_INTERVAL_FAULT=local-payment`.
Both injections were cleaned up and a fresh checkout succeeded after each.
Replay the retained private records with the following command.

```text
python -m scripts.payment_observations artifacts/common-checkout/d6db5a34292e402785849a14ade60151
```

## Linked payment evidence

[Development replay](../evaluation/recall_development/linked-payment.json)
adds payment HTTP metrics and authorization logs to the seven reads.
Projection 2.3 also binds the payment server span ID. The same nine reads
were captured for each new window of six checkouts. The metric signals
an increase for a route and status over the wider scrape window. Only the
logs and traces link individual requests. Each log must match exactly one
trace, span, route, status and event interval. A late completion requires
both a log after client termination and duration exceeding the interval
from payment span start to client termination.

The baseline matched six successful requests and produced a handoff.
The two failure windows each resolved three references and passed the
Evidence Gate for a limited observation, payment HTTP 503 or completion
after a client transport error. Neither identifies configuration, settles
transaction state or authorizes retry. The replay receives no fault labels.

The first development check rejected the 503 window because one logged
duration exceeded its span by about 27 microseconds. Simulator middleware
starts timing before entering the server span. After inspecting these data,
we bounded duration by elapsed time from order start to the payment event,
retaining the in-span event check. This adjustment requires fresh validation.
No window counts as independent confirmation.

Capture used the local common checkout test with
`AGENTOPS_INTERVAL_FAULT=local-payment-linked`. The test process exited
during a session interruption. All 27 records and their audit pairs were
verified separately. Payment was healthy, no active fault state remained
and a new checkout returned 200. Replay with retained local records.

```text
python -m scripts.linked_payment artifacts/common-checkout/179ab26c136f45908403123861c88699
```

## Payment controls

[Fresh development replay](../evaluation/recall_development/payment-controls.json)
checks the timing rule from 447a8f70 without changing its bounds. The
previous three windows must reproduce their archived report before the
new four are scored. The verifier rejects reused incident, workflow,
evidence or trace IDs across those seven windows. The simulator and
fault definitions are shared, so this cannot establish held-out recall.

Each new window contains six checkouts and the same nine reads. Only
verified observations reach the selector. The baseline matched six
payment logs and produced a handoff. Payment HTTP 503 and late completion
each passed with three resolved references. Inventory 503 with no payment
path, metric increase or access log went through inventory checks. The
Redis timeout candidate passed with three references. Removing the trace,
padding citations, proposing a competing mechanism, aging evidence or
expiring it each resulted in handoff. Mixed payment and inventory paths
and conflicting payment signals are covered by unit tests. This routing
covers only these paths and has no recovery authority.

The opt-in common checkout test used
`AGENTOPS_INTERVAL_FAULT=local-payment-controls`. Each injection was
cleaned up and a new checkout returned 200 after each restoration.
Replay both retained private archives in order.

```text
python -m scripts.payment_controls artifacts/common-checkout/179ab26c136f45908403123861c88699 artifacts/common-checkout/33580e57008a4cacafe9c05bce0fd747
```

## Order controls

[Order replay](../evaluation/recall_development/order-controls.json)
extends the nine-read selector to early order errors and memory retention.
It checks the previous payment and inventory reports and rejects repeated
incident, workflow, evidence or trace IDs across ten development windows.
Each new window used six fresh checkouts. The selector receives evidence
without scenario names. These windows share simulator definitions.

The baseline went to handoff. The early failure window contained six
order HTTP 500 logs with matching traces, no inventory reservation or
payment activity, and a matching order metric. Three references resolved
and the Gate passed the observed error claim. Deployment attribution
remains unknown.

The injected memory leak was missed. All six checkouts succeeded, with
linked payment logs and six continuous retention samples. Retained bytes
rose by 5,242,880 while process anonymous bytes rose by 4,423,680. The
existing selector requires process growth at least as large as retained
growth. It handed off before the Gate. Keep this miss in the record.
The two process snapshots alone do not explain the difference. Compare
time-aligned samples and release controls before changing any rule.

The local common checkout test used `AGENTOPS_INTERVAL_FAULT=local-order-controls`.
Both faults were cleaned up and restoration checkouts succeeded. Replay
the private captures in chronological order.

```text
python -m scripts.order_controls artifacts/common-checkout/179ab26c136f45908403123861c88699 artifacts/common-checkout/33580e57008a4cacafe9c05bce0fd747 artifacts/common-checkout/c42d8a56641b46dcb3a34dda1549febd
```

## Aligned memory observations

[Development replay](../evaluation/recall_development/aligned-memory.json)
uses the nine checkout reads plus six anonymous RSS probes. Each extra
probe starts after its order span and ends before the next order starts
or the window closes. All eight probes must identify the same process.
The adapter records a sampling interval, so exact simultaneity is unknown.

| Fresh checkout window | Outer RSS delta (bytes) | First to last post-request RSS delta (bytes) | Retained growth (bytes) | Both selector outputs |
| --- | ---: | ---: | ---: | --- |
| Baseline | 3,227,648 | 2,297,856 | No retention attributes | Handoff |
| Injected retention | 5,726,208 | 5,382,144 | 5,242,880 | Continuous retention |

Both comparisons use the same instrumented traffic. Neither reproduces
the earlier miss. Extra probes can affect timing. These selector results
give no evidence of improved recall and do not constitute Gate decisions.

Three disposable, network-disabled simulator containers exercised the
same bounded allocator with real process samples. A release after four
allocations and a release followed by catch-up allocation both led to
handoff. The latter reached the same final byte count as uninterrupted
growth. Tests separately substitute favorable RSS growth to isolate
the release check. These controls do not exercise the HTTP path.

The local common checkout test used `AGENTOPS_INTERVAL_FAULT=local-aligned-memory`.
Fault cleanup and the restoration checkout succeeded. The command below
replays the private windows and archived allocator series. Initial report
creation runs one container per control. Existing reports are verified
without rerunning the controls.

```text
python -m scripts.aligned_memory artifacts/common-checkout/f7f9309b25f34a7bb8f0f6d1734b2480
```

## Repeated memory comparison

The [local schedule](../evaluation/recall_development/memory-repeat-plan.json)
was hashed before capture and is committed with the [results](../evaluation/recall_development/memory-repeats.json).
It used measurement code from 2759a437. Each of three rounds included six
normal and six injected checkouts followed by growth, release and rebound
in separate allocator containers. The prior pilot stays outside the counts.
Replay checks all three attempts, restoration, the pilot archive and
disjoint incident, workflow, evidence and trace IDs. No run was replaced.

| Injected window | Outer RSS increase (bytes) | Aligned RSS increase (bytes) | Selector outcome |
| --- | ---: | ---: | --- |
| 1 | 5,349,376 | 5,025,792 | Outer only |
| 2 | 5,464,064 | 5,398,528 | Both |
| 3 | 5,730,304 | 5,419,008 | Both |

Each retained increase was 5,242,880 bytes. In round one the aligned
reading fell short by 217,088 bytes. Neither method flagged any normal
window. All three allocator growth controls were detected. All three
releases and all three rebounds went to handoff.

The extra 36 RSS reads took 19.235 seconds in total. The sum of six
adapter read intervals per window ranged from 2.693 to 3.996 seconds
with median 3.052 seconds. Both selectors used the same instrumented
traffic, so this does not measure added checkout latency. About 2 hours
48 minutes elapsed between round two's last evidence and round three's
first sample. All six sampling windows met the 30 second bound.

Keep the outer selector. This small development comparison provides no
basis to promote the extra probes or claim improved recall. It did not
invoke the Gate or any model. The previous outer miss remains recorded.

Use `python -m scripts.replay_memory_repeats` with the private archives.
The one-shot capture command `python -m scripts.capture_memory_repeats --local-simulator`
requires a clean capture destination and modifies the local simulator.
New runs need separate archives and cannot replace the published observations.

## Database checkout evidence

[Development replay](../evaluation/recall_development/database-checkout.json)
adds two order service reads to the nine checkout reads. PostgreSQL
operation metrics and linked database events accompany projection 2.4,
which binds each save span to its parent order after payment. The metric
indicates an increase over a wider scrape interval. The six individual
requests are identified by their traces and logs.

The baseline produced six successful saves and a handoff. In the injected
window all six requests reached successful inventory and payment calls,
then failed saving the order. Each returned order 503 and gateway 502.
Pool snapshots at entry showed five connections and zero idle. The four
readiness failures are excluded from the six order failures.

The intended timeout claim lacked evidence. Loki returned zero linked
pool timeout events. The simulator wraps both connection acquisition
and the operation in the same timeout in `dependencies.py`. Even that
timer alone cannot identify which phase timed out. After inspecting the
development data we limited the candidate to failed saves with no idle
connections observed at entry. The Gate resolved the error metric,
operation logs and checkout traces for this narrower observation.
Pool exhaustion remains unconfirmed. No recovery or retry is authorized.

The opt-in local common checkout test used `AGENTOPS_INTERVAL_FAULT=local-database`.
Cleanup restored the order configuration and a fresh checkout succeeded.
Verify the retained private evidence with the following command.

```text
python -m scripts.database_checkout artifacts/common-checkout/010baa1ac6b24888a9ccda8e9e7cbc5c
```

## PostgreSQL phase controls

[Tempo replay](../evaluation/recall_development/postgres-phases.json)
covers four read-only calls in an isolated process in the local order
container. The probe verifies the simulator dependency source hash and
uses a separate asyncpg pool per case. All five slots are held at entry.
The occupied case keeps all five. The other cases return one holder
immediately before acquisition. The existing store applies one shared
deadline, set to 500 ms for this development probe.

| Case | Acquired | Observed phase | Span duration (ms) |
| --- | --- | --- | ---: |
| Normal SELECT | Yes | Completed | 1.70 |
| All connections held | No | Acquisition timeout | 501.14 |
| Slow SELECT | Yes | Execution timeout | 505.86 |
| Delayed context exit | Yes | Release timeout | 502.13 |

The slow query uses PostgreSQL sleep. The release control inserts a
delay before leaving the acquisition context and does not simulate a
driver malfunction. Only an interrupted acquisition at full capacity
with zero idle slots at both measurements and no successful acquisition
qualifies as a pool wait timeout. The classifier consumes projected
attributes without case names. Cancellation alone cannot establish a
timeout. The outer store must also report a timeout cause.

The probe sent spans under a separate development service through the
local OpenTelemetry Collector. All four were read back from Tempo by
trace ID. This verifies the probe export path. The earlier checkout
archive still lacks phase evidence. The frozen simulator, runtime Gate,
and recovery permissions are unchanged.

Replay retained private traces with `python -m scripts.replay_pg_phases`.
The opt-in `--capture-local` mode requires an unused archive directory.
Use `--resume-export` to fetch missing traces after IDs have been saved.
New measurements have different trace hashes and timings and cannot
replace the published archive.

## PostgreSQL checkout phase controls

[Checkout replay](../evaluation/recall_development/postgres-checkout-phases.json)
retains two attempts. In v1 the simulator role lacked TEMP privilege.
Normal, execution and release cases failed before insertion and remain
unresolved. The occupied case timed out waiting. No privileges changed.

In v2 a disposable Compose process used the gateway and order ASGI
handlers, local inventory and payment HTTP services, and the original
PostgreSQL order insert in a rollback-only transaction. Inventory
reservations used fresh simulator SKUs and are outside that transaction.
A separate query confirmed each test order was absent after rollback.
Even the normal 200 therefore describes handler behavior only.

| Case | Gateway / order | Insert returned | Phase evidence |
| --- | --- | --- | --- |
| Normal | 200 / 200 | Yes | Completed |
| All slots held | 502 / 503 | No | Acquisition timeout |
| Slow SQL after insert | 502 / 503 | Yes | Execution timeout |
| Delayed context exit | 502 / 503 | Yes | Release timeout |

Each case started at five of five connections and zero idle. Controls
returned one slot after the entry measurement. Slow SQL used PostgreSQL
sleep after the insert and before rollback. The release delay followed
rollback. A single 500 ms deadline covered all three phases. The replay
binds phase attributes to the save span inside its order and checks the
checkout path, downstream successes and observed gateway response.
Repeated export batches must agree on resource attributes.

These are development traces from instrumented handlers. They cannot
repair missing evidence in historical captures, prove independent recall
or authorize recovery. No runtime or frozen evaluation code changed.

Run `python -m scripts.replay_pg_checkout` with both private archives.
The v2 capture command `python -m scripts.capture_pg_checkout` requires
a fresh local capture directory and runs simulator transactions. It
cannot reproduce v1 or replace the archived trace hashes.

## Pool wait evidence gate

The [four local checkouts](../evaluation/recall_development/pool-wait-gate.json)
pair a Tempo save span with a separate task reading asyncpg gauges in the
same process. This gives two gateway evidence types sharing one failure
domain. All three timeout cases had zero idle connections at all three
samples. Only acquisition timeout passed the pool wait claim. Execution
timeout, release timeout and normal completion required human handoff.
This is a replay decision and performs no recovery.

Require a full pool with no idle slots at entry and timeout, no acquisition
or insert, and three ordered full, zero-idle readings inside the same save
span spanning at least 250 ms. Readings cannot establish continuous
occupancy between samples. The gate refused either source alone, unresolved
counter-evidence, stale evidence before expiry and expired evidence.
The counter-evidence control also lacks a second supporting source.

Run `python -m scripts.pool_wait_gate` with the private sampled-v1 archive
to verify the saved result at collection time. For a fresh local Compose
experiment use `--capture-local` in a separate checkout without prior
capture or output. Timestamps and hashes vary. Order writes roll back
and absence is checked. Simulator inventory reservations on unique SKUs
remain outside that transaction. These development cases provide no
independent confirmation or estimate of model recall.

## Six checkout families

[Development replay](../evaluation/recall_development/six-checkout.json)
covers one baseline and one local injection per family, six checkouts each.
All windows used the same eleven reads. Two order resident probes bracket
the traffic. Four metric and log pairs cover inventory dependencies, order
HTTP, payment HTTP and order database dependencies. Gateway traces bind
the other observations to each checkout. The selector takes an evidence
store and receives no expected scenario argument. Archive names are used
for bookkeeping. Swapping the HTTP and Redis directory names leaves their
decisions unchanged.

Each of the six candidate reports resolved three references at collection
time. The observations were early order HTTP 500, Redis timeout, payment
HTTP 503, payment completion after client error, continuous retention and
failed PostgreSQL saves with no idle slots at entry. The baseline required
human handoff without a failure claim. Health probes cannot count as order
saves. Inconsistent save events veto other branches before the remaining
nine reads are evaluated.

This development replay uses deterministic checks and reused thresholds.
It cannot establish configuration or deployment causality, continuous
pool occupation, the phase of a failed save or a model quality gain.
Retain the two earlier retention misses. Test missing and contradictory
evidence for every branch before independent confirmation.

To collect locally set `AGENTOPS_INTERVAL_FAULT=local-six` for
`python -m pytest --no-cov -qs tests/unit/test_http_intervals.py::test_local_common_checkout`.
This changes local Compose services and leaves simulator transactions.
Each fault is cleaned and a healthy checkout is required before continuing.
Run `python -m scripts.six_checkout <archive>` on the original private
directory to compare bytes. For fresh captures use a separate checkout
without the previous summary. Timestamps and hashes change. Set
`AGENTOPS_SIX_ARCHIVE` to the original directory for the private replay test.

## Six checkout refusal controls

The [offline matrix](../evaluation/recall_development/six-checkout-controls.json)
uses the seven existing windows in the preceding replay. Array positions
follow the eleven reads listed in the file. Removing each record separately
produced 77 handoffs for incomplete plans. Changing one projection per read
produced 77 more handoffs. All stopped before the generic Gate. The original
seven decisions still reproduce byte for byte.

The controls change process identity, reservation outcomes, HTTP status,
save activity, readiness ownership or one trace status. The first database
HTTP metric was a readiness probe. Changing its status alone left the
decision unchanged. The conflict test targets the order route explicitly.

The common replay now requires matching inventory activity even on payment
and database paths. Successful inventory events lack trace IDs in this
projection. Each must fall between the Redis and inventory span ends of
exactly one request, with six distinct matches and a positive operation
metric. Errors also require matching trace and span IDs. This temporal
association is weaker than an explicit link. Early order failures require
no reservation activity.

Run `python -m scripts.six_checkout_controls <archive>` in a standalone
process. It checks the original archive, substitutes rows in memory after
verification and checks the originals again. Missing records are removed
from a copy of the restored record map. Broken archives still fail replay.
These are synthetic challenges to content checks on reused development
data. They do not measure provider performance or artifact tamper detection.

## Checkout report scope

The [report matrix](../evaluation/recall_development/checkout-reports.json)
uses the registered DIAGNOSE response schema directly. The earlier
structured-hypothesis/1.0.0 vocabulary covers only reservation timeouts
and retention. This offline reviewer limits DiagnosisReport 1.0.0 to
one of six observation templates, three exact supporting IDs, the
matching incident, no gaps and no counter-evidence. Duplicate JSON keys
are refused. A valid format alone cannot establish an observation.
The reviewer independently checks the eleven reads and resolves the
submitted claim at collection time through the existing Gate.

| Permitted observation | Required sources | Remains unknown |
| --- | --- | --- |
| Order 500 and gateway 502 | Order HTTP metrics, logs and trace | Internal cause and deployment |
| Reservation timeout | Inventory dependency metrics, logs and trace | Underlying Redis cause |
| Payment 503 | Payment HTTP metrics, logs and trace | Configuration and deployment |
| Late payment completion | Payment HTTP metrics, logs and trace | Transaction outcome and retry safety |
| Retained and process memory growth | Two order resident probes and trace | Allocation source and future behavior |
| Save failure with zero idle at entry | Database operation metrics, events and trace | Failed phase and sustained occupancy |

The same six scripted reports were tried on every window. Six matched,
36 were withheld including all six on the baseline. Seven explicit
handoffs stayed handoffs. Ten edits to each matching report tested missing,
extra, substituted and fabricated citations, foreign incidents, gaps,
counter-evidence, inflated causal claims, unjustified certainty and
action instructions. All 60 stopped before the submitted claim reached
the Gate. Each matching report resolved three references.

Run `python -m scripts.checkout_reports <archive>` with the original
private eleven-read capture to reproduce the summary. These templates
require exact statement, uncertainty and explanation text. A paraphrase
can be refused. This checks schema capacity and offline content rules
only. No provider generated these answers, no recovery was attempted and
the registered runtime adapter has not changed. Observations do not
establish fault-family Top-1, remediation eligibility or model recall.

## Checkout context on the wire

The [mock transport replay](../evaluation/recall_development/checkout-context.json)
uses the existing structured DIAGNOSE adapter with candidate profile 1.12.
The in-process HTTP handler reads only the serialized context to choose
a scripted observation. All windows receive the same six choices without
their evidence positions. The order status choice uses a fixed alias to
avoid copying a scenario slug. The reviewer converts it back before
checking the existing report vocabulary. No selector decision, archive
name or expected answer is included. The harness checks every serialized
request against the seven window names and checks context equality.

The eleven verified summaries retain their exact evidence IDs. Trace and
span IDs become local numbers, process identity is checked locally and
timestamps become nanoseconds relative to the trace window. Logs and
checkouts are sorted in time order. All six retention points and the
before and after collection markers survive. Only known telemetry fields
and enumerated string values are accepted. Context sizes ranged from
6,196 to 11,466 bytes against the adapter limit of 32,768 bytes. This
bound excludes the system message and output schema.

Six scripted observations reproduced the reviewed reports. The baseline
went to handoff. All six explicit gap controls passed schema validation
but were withheld by the report reviewer. Each of six unknown-reference
controls exhausted one repair and produced a safe handoff. The 25 mock
requests include those six repairs. The usage fields in mock responses
are fixtures and provide no cost or token measurements.

Run `python -m scripts.replay_checkout_context <archive>` with the original
private eleven-read archive. Tests use `AGENTOPS_SIX_ARCHIVE`. The adapter
does not contact a provider. This development exercise checks serialization
and refusal routes. It provides no evidence of model selection quality,
independent confirmation, fault-family scores or recovery eligibility.

## Four-group input and scoring audit

The [compatibility audit](../evaluation/recall_development/checkout-compatibility.json)
replays the seven development windows through the mock adapter before
opening the six simulator v1 manifests. These are reused inputs with
zero independent cases and zero scored attempts. Run
`python -m scripts.audit_checkout_comparison <archive>` with the private
eleven-read capture. The public summary retains hashes and aggregate
measurements without raw records.

The frozen snapshot adapter looks up tool and service. Eleven reads
produce seven such keys. Order metrics occur four times and order logs
twice. The development snapshot binds service, source, policy and probe
position to immutable bytes. It checks every read against the original
context and requires matching input digests for rules, single model,
controlled graph and graph with confirmed memory. The audit assigns one
snapshot to four input slots. This tests input preparation only. Actual
arm execution, budget parity and interleaving remain unverified.

The closed 200-case protocol used three arms. Its history status remains
BLOCKED_EXTERNAL_DATA. FC5 requires authorized, redacted and confirmed
prior closures. Simulated history cannot fill that slot. The previous
run and its scoring implementation remain unchanged.

| Simulator family | Evidence across six requests | Attribution limit |
| --- | --- | --- |
| Redis timeout | Redis timeout on all six failed reservations | Timeout mechanism observed. Its upstream cause remains unknown. |
| Downstream latency | Payment ran 3002–3003 ms. Client spans ended 2001–2003 ms after payment started. | Late completion observed. The timing difference does not establish transaction safety. |
| Order HTTP 500 | Six order 500 responses | No deployment read establishes version or onset. |
| Bad configuration | Six payment 503 responses | No configuration rejection or payment readiness event in the projection. |
| Database pool exhaustion | Five connections with zero idle at each save entry | No linked acquisition timeout or sustained occupancy record. |
| Memory leak | Retained bytes grew from 1 to 6 MiB in 1 MiB steps | The reported 32 MiB cap was never reached. Deployment attribution is absent. |

The registered comparison asks for exact public cause IDs. Its scorer
compares each ID literally, including for Gate true positives. None of
the six observation IDs qualifies. The isolated scorer tests exercise
this mismatch without writing outcomes. Keep observation support and
cause-level scoring separate. A new protocol must define the permitted
claims, evidence requirements, matched controls and refusal rules before
collecting independent data. Never relabel the earlier reports for credit.

## Dependency cause contracts

The [development replay](../evaluation/recall_development/checkout-causes.json)
creates new scoped proposals directly from the eleven-read snapshot.
It preserves the previous observation reports. The deterministic selector
receives no scenario name. It requires exactly one supported dependency
path, otherwise it emits a handoff. Each proposal must match the closed
DiagnosisReport template and exact references. The reviewer rechecks the
original eleven reads, the corresponding observation and the submitted
claim through the Gate at capture time. The two-second thresholds apply
only to the simulator defaults in app.py and dependencies.py.

* Redis requires all six reservations to show an explicit Redis timeout,
  error status, at least two seconds of Redis operation time, inventory
  503, linked failure events and an error metric. Three references resolved.
  One Redis operation ended 81,963 ns after its order span ended. The claim
  concerns inventory reservation timeouts. It cannot establish that every
  order client received an inventory failure before returning.
* Payment requires six authorizations over two seconds in both linked
  access logs and server spans, successful payment HTTP status, server
  completion after the order client failed and corroborating order errors.
  Five references resolved. Transport failure does not identify the
  exception type, payment settlement or retry safety.

Two of fourteen report and window combinations passed. Automatic selection
matched both and handed off the baseline and four other faults. The
selector rejected 22 edited projections across the two positive windows.
These empty one cited read at a time, contradict one of six traces or
shorten durations. The report reviewer withheld 20 separate edits including
invented citations, gaps and stronger causal assertions. Only the original
windows have archived telemetry. These synthetic controls test predicates.

Run `python -m scripts.checkout_causes <archive>` on the private development
archive. The result is deterministic development evidence only. Reused
windows and post-inspection rules cannot count toward confirmation or
a four-arm quality comparison. No provider or recovery call is made.
