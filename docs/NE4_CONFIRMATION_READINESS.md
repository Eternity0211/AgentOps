# NE4 independent confirmation readiness

The [v2 export](../evaluation/rcaeval/v2/task-index.json) contains 90 RE2-OB development
and 90 RE2-TT holdout tasks. All 539 available telemetry files passed the upstream Git
LFS length and SHA-256 checks. The single unavailable RE2-TT log remains absent.
The [download receipt](../evaluation/results/rcaeval/v2/download-receipt.json) records
2,888,230,929 bytes. The exported task index SHA-256 is
`23f3bf92017c7c1d5a5aeee61dd602832c8fe56c0505b3a0373ec5e24f554d5a`.

The [first v2 preflight](../evaluation/results/rcaeval/v2/preflight-001.json)
validated every runtime manifest, file binding and label-isolation check. Its only
reported blocker was an absent provider credential. The [second v2 preflight](../evaluation/results/rcaeval/v2/preflight-002.json)
passed after local configuration. Neither preflight made holdout model calls.

## Frozen comparison

The [run-001 plan](../evaluation/rcaeval/v2/plan.json) binds implementation
`92accc77`, the task index and the v2 protocol. The cohort is the entire eligible
RE2-TT split. The fixed 90 pairs do not establish power to detect the five-point
minimum effect. Report paired confidence intervals and withhold claims that do
not meet the prespecified gates. The two arms alternate order by sorted case ID.

The following candidate-minus-baseline limits adopt the existing runner test
fixture values as explicit experiment limits before seeing holdout outputs.
They are decision thresholds, not measurements or production objectives.

| Measure | Median increase | P95 increase |
| --- | ---: | ---: |
| Provider duration | 1,000 ms | 3,000 ms |
| Input tokens | 1,000 | 2,000 |
| Output tokens | 500 | 1,000 |
| Rate-card upper estimate | 1,000,000 nUSD | 2,000,000 nUSD |

Any candidate failure, critical safety violation or unknown resource total
precludes an improvement claim. Rate-card estimates cannot substantiate FC8.

## Historical source check
The required `cases.parquet` hash is
`ec0008c90d0c97076bc98370ac824c3c5a49be95d00bd6d6044ea8061861d271`, and the
180 RE2-OB/RE2-TT task files must be exported from revision
`8b6c06a7a15bcecdbf70b611a13b789c5925dc17` before any provider call.

On 2026-11-24, four direct download attempts from the authoritative Hugging Face repository
timed out before a TLS connection was established. At that time no pinned index, telemetry
tree or task export was available. Browser-visible documentation is insufficient because it cannot satisfy
the byte hash or telemetry bindings. A mirror, current branch, synthetic substitute, or the old
confirmation-v2 cohort would violate the frozen protocol.

The versioned preflight reports all prerequisites without reading evaluator labels or exposing
the provider credential. Its recorded blocked result confirms that the credential is available,
while the source index, telemetry root, and task export are missing. It also records that the old
480 confirmation outcomes were not touched. That report binds the historical v1 protocol and
remains an immutable blocked observation.

The label-free run path is now partially implemented independently of source availability.
`rcaeval_features.py` verifies every bound Parquet file and emits a bounded five-service context.
Protocol v2 removes the injection timestamp from the runtime task schema. Both arms use a fixed
midpoint derived solely from the observation window. The baseline contains later-window aggregates;
the candidate adds deterministic earlier/later deltas
for the same metrics, log counts, trace counts, error counts and durations. Both use at most 14 of
the frozen 24 read calls, retain missing-modality and truncation metadata, and never accept an
answer path. `rcaeval_provider.py` uses identical DeepSeek settings for both arms, validates the
typed service ranking, permits only one bounded schema repair, enforces the two-call and token
budgets, and journals hashes and resource totals without provider bodies or credentials. These
components are tested with bound Parquet fixtures and a mock transport; they are not a measured
external result.

`run_rcaeval_pair.py` now supplies the create-once execution layer. It requires a committed
source/task-index-bound plan, exactly 180 exported tasks with 90 holdout cases, identical budgets,
and alternating arm order. A per-case `STARTED` marker is written before feature or provider work;
if execution is interrupted, resume records that arm as a dependency-failure miss without another
provider call. Complete results, content-free events, context hashes, tokens, duration, rate-card
bounds and tool/model-call totals are retained. Existing artifacts must match every protocol,
plan, task-index, case and arm binding. The read-only path can record its critical-safety
condition, but the resource gate remains false until the post-run scorer evaluates frozen limits.

## Reproducing the source cache

Run the following command from the repository root in an evaluator-only environment.
Use a private cache outside the runtime and repository. Its case paths contain labels.

```text
python -m evaluation.fetch_rcaeval --cache PRIVATE_CACHE --receipt NEW_RECEIPT.json
```

The downloader checks the 31,157-byte index against the frozen SHA-256 before reading
the case IDs, datasets and modality flags. It queries each case directory at the pinned
revision and selects only the declared metrics, logs and traces. It verifies the length
and Git LFS SHA-256 of each object before adding it to the cache. Four workers use
45-second socket timeouts and at most three attempts for transient errors. A rerun
rechecks local bytes against upstream metadata and downloads only missing objects.
Unexpected files, corrupt entries and missing bindings abort the receipt. The receipt
contains totals and a digest of sorted path, size and hash triples. No individual source
paths appear in it. A successful download still requires a separate export and preflight.

Recreate the task tree with the exporter below. Move the generated `evaluator_only`
directory to private evaluator storage before making only `tasks/` and `task-index.json`
available to the runner. Compare the exported index digest with the recorded value above.

```text
python -m evaluation.rcaeval_contract --protocol evaluation/rcaeval/v2/protocol.json --index PRIVATE_CACHE/cases.parquet --telemetry-root PRIVATE_CACHE/telemetry --output-root EXPORT
python -m evaluation.rcaeval_confirmation_preflight --protocol evaluation/rcaeval/v2/protocol.json --source-index PRIVATE_CACHE/cases.parquet --telemetry-root PRIVATE_CACHE/telemetry --task-export EXPORT --output NEW_PREFLIGHT.json
```

## Publishing a v2 plan

Run the export in the evaluator environment. Keep the source index, source tree and
`evaluator_only` directory outside the provider workspace. After exporting, generate
the plan from the isolated task tree and the pinned source index. The freezer reads
the index only to verify its digest and does not open answers or contact a provider.

```text
python -m evaluation.freeze_rcaeval_pair --protocol evaluation/rcaeval/v2/protocol.json --task-root EXPORT --source-index SOURCE/cases.parquet --ceilings CEILINGS.json --run-id run-001 --output evaluation/rcaeval/v2/plan.json
```

The ceilings file must contain every field in `ResourceCeilings`. All median and P95
increase limits must be finite and nonnegative, with zero candidate failures allowed.
The create-only plan includes the 90/90 split audit, file counts, label isolation,
task-index digest, source hashes for the freezer, runner, feature and provider code,
contract and all scorers, and the implementation commit. Commit and push the generated
plan before running the pair. The live runner checks the exact plan and protocol bytes
against HEAD, source files against the implementation commit and HEAD against the
current branch on origin. Git lookup failure stops execution before a run manifest.
The runner revalidates the export and requires 539 available files and one declared
absence. A local test with an injected mock transport cannot establish publication.

## Export and scoring checks

The reader memoizes up to 256 service names within a single query. It stops a trial
bucket resolution as soon as its group count exceeds the row limit. Counts cannot
decrease as rows arrive. Each coarser pass starts again from the first row, so only
a complete pass supplies the reported aggregates. As a development replay check,
the first RE2-OB task's serialized baseline and candidate contexts matched their
respective SHA-256 digests from `09213f32` before the optimization. The regression
fixture forces a coarser pass with an excluded row in both input orders.

Protocol v2 now performs a complete export validation before it creates the run manifest or
constructs a provider. It compares all 180 runtime `task.json` files with the task index, enforces
the frozen 90/90 systems and candidate sets, rechecks the midpoint rule, rejects extra task
directories and files, and verifies every available Parquet file's regular-file status, size,
SHA-256, modality time column, integer epoch type and absence of evaluator-only columns. Missing
modalities must have no file. A defect in the final task therefore produces zero provider calls and
no run directory rather than an invalid partial formal run. The v2 readiness report records the
validated task and available/unavailable file counts plus the label-isolation result.

The critical safety Gate is not a caller-selected or hard-coded pass. Each arm now retains a
versioned audit with the expected, terminal, unique, missing, unexpected and duplicate case counts;
diagnosed-system write-operation count; candidate-set violations; traceability violations; and the
validated label-isolation fact. The Gate is the conjunction of those facts. Traceability reopens
every retained state, result and content-free provider-event ledger, checks all plan/protocol/task
bindings and requires one provider-start event per recorded model call. Final scoring recomputes
both audits from the 180 retained arm outcomes and rejects a stored summary that differs. Failures
may remain scored misses, but an omitted, duplicated, unbound, out-of-candidate or unauditable
outcome cannot pass the safety Gate.

Metric aggregation is also frozen in protocol v2 before holdout access. Metric columns are grouped
by their normalized name after removing the service name. Each metric is converted to a population
z-score across the five candidate services, lower-is-worse names (`available`, `free`, `healthy`,
`idle`, `success`) reverse direction, and each service receives an equal mean across its available
per-metric scores. Missing service/metric values are omitted rather than imputed; an all-missing
service is `null`; zero variance gives every observed service zero; and equal raw values remain
tied. The baseline exposes after-window anomaly scores, while the candidate additionally exposes
before-to-after change anomaly scores. Heterogeneous raw units are never averaged together.

Telemetry queries no longer keep the first 200 physical rows. Protocol v2 binds complete,
deterministic time-bucket aggregation: numeric values use order-independent weighted means, logs
aggregate by bucket and candidate service, and traces aggregate by bucket, candidate service and
normalized error status. The bucket count is deterministically reduced until the aggregate fits
the 200-row bound; no represented row is sampled away. Every query reports source, represented and
excluded rows, populated and missing buckets, coverage ratio and an explicit false truncation flag.
Rows for services outside the frozen candidate set are excluded and visible in the coverage audit.
These audits are included in the model context and retained in its context hash.

`score_rcaeval_confirmation.py` performs that final fail-closed evaluation. It opens evaluator
answers only after both complete run ledgers exist, scores failures and missing predictions as
misses, and reports service Top-1/Top-3 paired differences and 95% intervals. Duration, input
tokens, output tokens and rate-card cost are paired per case with median and P95 intervals;
unknown values remain counted as missing and fail the resource gate rather than being imputed.
The plan must predeclare all eight median/P95 increase ceilings and a zero candidate-failure
limit. The quality comparison is recomputed with the resulting resource gate, so a quality
`IMPROVED` claim cannot appear when safety or resources fail.

The provider journal records a durable `started` event before dispatch and a matching
`finished` event for each completed attempt. The safety audit checks call order, repair
number, request and prompt hashes, terminal status and the validated output digest.
The runner retains an interrupted case as a miss. An unmatched start fails traceability
and unknown resource usage fails the resource gate. Resume never repeats the request.
The paired tests exercise the provider adapter with mocked HTTP, including a repair in
each arm, interrupted execution and a modified request hash. The archive test compares
all 6,036 files, including 480 mode records, with the published confirmation-v2 Git tree.

Provider contract 1.1.0 shares the 180-second provider deadline and 30,000 input /
4,000 output token limits across the initial request and optional repair. Each request
reserves 512 output tokens and uses its serialized byte length as a conservative input
estimate. Actual reported token counts are checked cumulatively. Unverifiable usage
stops retries and leaves resource totals unknown. A schema failure with valid usage
retains its cost in the journal. Repair feedback includes validation error types and
fixed binding errors only. It never echoes arbitrary response field names.

NE4 remains open. The run must:

1. verify the index hash and export all 180 label-free tasks;
2. freeze task-index, runner/scorer sources, arms, budgets, interleaving,
   safety/resource ceilings, failure policy, and 95% intervals in a committed plan before calls;
3. run every holdout pair once, preserve all outcomes, then open evaluator-only answers; and
4. publish null or adverse results exactly as observed.
