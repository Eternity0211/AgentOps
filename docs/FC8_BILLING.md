# FC8 billing reconciliation

The local [lab census](../evaluation/billing/v1/confirmation-v2.json) and
[RCAEval census](../evaluation/billing/v1/rcaeval-v2.json) contain measured
usage. The archived event logs lack provider account and per-request
billing timestamps. Neither an authorized line export nor a separate
attestation of the account and exact window is available in the project.
All actual costs and invoice match rates remain unavailable.

| Comparison and arm | Calls | Failed calls included | Input tokens | Output tokens | Ambiguous after usage check |
| --- | ---: | ---: | ---: | ---: | ---: |
| Lab rules | 0 | 0 | 0 | 0 | 0 |
| Lab single agent | 322 | 2 | 698,290 | 97,302 | 33 |
| Lab controlled graph | 438 | 5 | 1,060,037 | 144,639 | 33 |
| RCAEval baseline | 90 | 0 | 149,471 | 4,825 | 0 |
| RCAEval candidate | 90 | 0 | 156,644 | 4,817 | 0 |

A repeated payload can have the same request hash in two arms. In the lab,
480 calls share a hash with another call. Input and output token counts still
leave 66 ambiguous calls across both arms. Even a complete export with those
three fields could uniquely identify at most 694 of 760 lab calls. These
counts are a feasibility result. They say nothing about the amounts charged.

## Offline verification

Run from the repository root. These commands never contact the provider.

```powershell
python -m evaluation.reconcile_billing confirmation-v2
python -m evaluation.reconcile_billing rcaeval-v2
python -m pytest --no-cov tests/unit/test_reconcile_billing.py
```

The reader pins each archive manifest, verifies each listed event file,
pairs start and terminal events and checks counts by arm. It excludes tool
audits and keeps failures and repairs. No model outputs or labels enter
the join. The synthetic tests use invented amounts only for verification.

## Private normalized inputs

Keep billing files in an authorized private location outside Git. A billing
reviewer must verify the original export and independently establish the
account, run window and links between provider records and local request
hashes. If only daily totals exist, leave reconciliation unavailable.
Never derive links from row order, token counts alone or a price estimate.

The CLI accepts two strict JSON objects. Use the archive digest published
in the corresponding census. Digests are lowercase SHA-256 hex. Supply
timezone-aware timestamps, preferably UTC. All counts and nanodollar amounts
are nonnegative integers. One USD is 1,000,000,000 nanodollars.

* The independent scope file contains `archive_sha256`, `account_sha256`,
  `start`, `end`, `provider` set to `deepseek` and `currency` set to `USD`.
* The normalized invoice contains `schema_version` set to
  `fc8-invoice/1.0.0`, a matching `scope`, `source_sha256` for the original
  export, `total_nanousd` and a nonempty `lines` array.
* Each line contains `line_sha256` for its unique source row identity,
  `charged_at`, `amount_nanousd`, `request_hash`, `input_tokens` and
  `output_tokens`. The start is inclusive and the end exclusive. Split
  charges, credits and currency conversions require separate review.

With private paths assigned to the two PowerShell variables, run

```powershell
python -m evaluation.reconcile_billing rcaeval-v2 --scope $ScopePath --invoice $InvoicePath
```

Account and window attribution relies on the external attestation. The CLI
checks consistency, not authenticity of the source document. Duplicate row
identities, mismatched scope or inconsistent totals abort the join.
A key must occur exactly once in each ledger. The invoice match rate uses
all invoice lines as its denominator. The request match rate uses all archived
calls. Matched and unmatched amounts sum to the invoice total. Even one
unmatched line or call prevents reporting full arm costs.

FC8 also requires an authorized allocation of shared infrastructure,
a labor-rate decision, outcome denominators, paired costs and uncertainty.
The rules arm has no provider calls. Its total cost is unknown. This step
does not change frozen reports or authorize new provider requests.

## Unit costs and allocation scenarios

The offline comparison reads only the hash-verified aggregate scores and
the call census. The [lab counts](../evaluation/billing/v1/confirmation-v2-denominators.json)
include 120 faults and 40 controls per arm. The [RCAEval counts](../evaluation/billing/v1/rcaeval-v2-denominators.json)
measure service localization. Compare arms within each experiment.

| Arm | Attempts | Valid outputs | Correct Top-1 |
| --- | ---: | ---: | ---: |
| Lab rules | 160 | 150 | 0 |
| Lab single agent | 160 | 160 | 14 |
| Lab controlled graph | 160 | 160 | 47 |
| RCAEval baseline | 90 | 90 | 66 |
| RCAEval candidate | 90 | 90 | 75 |

The numerator includes the entire arm's expense, including failures and
controls. The valid-output count follows the published scorer and includes
valid abstentions. Correct Top-1 excludes safe abstentions. A zero denominator
makes a unit cost undefined. Neither experiment measured safe recovery.

Run `python -m evaluation.compare_billing confirmation-v2` or
`python -m evaluation.compare_billing rcaeval-v2` to inspect missingness.
With authorized private inputs use the corresponding run name and paths.

```powershell
python -m evaluation.compare_billing rcaeval-v2 --scope $ScopePath --invoice $InvoicePath --allocation $AllocationPath
```

Either private source can be omitted. The separate scope file is required
when either source is supplied. The allocation JSON must include these fields.

* Set `schema_version` to `fc8-allocation/1.0.0` and supply the matching
  `scope`, `infrastructure_receipt_sha256`, `labor_decision_sha256` and
  `infrastructure_pool_nanousd` for this experiment only.
* Supply one `primary` object and an `alternatives` array, empty if no
  alternatives are authorized. Each contains `allocation_rule_sha256`,
  `labor_rate_nanousd_per_hour` and `arms`.
* Each entry in `arms` contains `arm` using the exact denominator file key,
  `infrastructure_nanousd` and `labor_seconds`. Every arm must appear once.
  Infrastructure amounts must sum to the same measured pool in each scenario.
  Labor is the declared rate times supplied seconds divided by 3,600. This
  version supports one blended hourly rate per scenario. Zeros must be explicit.

The comparison uses rational arithmetic before rendering decimal strings at
18 significant digits. Differences subtract the first arm from the second.
A relative fraction divides by the first arm and is undefined for a zero
baseline. Each total requires all three components. The rules-only arm's
absent provider charge stays unknown. An invoice mismatch suppresses full
model costs even if infrastructure and labor have been reconciled.

The public files contain denominators only. Alternative allocation scenarios
express sensitivity to assumptions. Aggregate totals cannot identify paired
sampling uncertainty. Those intervals require linked incident-level charges
and outcomes, so `paired_confidence_intervals` remains null.

## RCAEval paired provider cost

Run `python -m scripts.paired_provider_cost` from the repository root to
verify the pinned holdout index, archive manifest, per-case results and
request journals. Each of 90 cases has one successful model call per arm.
All 180 usage keys are unique. Both arms returned 90 valid outputs, so
provider cost per attempted case and per valid output coincide here.
No authorized invoice was available during verification.

For private use supply the same independently reviewed scope and line
export as the aggregate comparison.

```powershell
python -m scripts.paired_provider_cost --scope $ScopePath --invoice $InvoicePath
```

The [offline report](../scripts/paired_provider_cost.py) requires a unique
join for every request, zero unmatched invoice lines and conservation of
both arm totals. It matches by request hash and both token counts, then
pairs by case ID. It emits only aggregate statistics. Any incomplete join
leaves the comparison null. Keep the report and inputs private.

The effect is the difference in arithmetic mean charges, candidate minus
baseline, in nanodollars. A zero baseline leaves the relative fraction
undefined. Resample whole paired differences 10,000 times with seed
20261222. Use order statistics 250 and 9750 for a descriptive 95% interval.
The exact two-sided sign test excludes ties and tests directional balance,
not the size of the mean difference. Related cases can reduce effective
sample size. This interval concerns variability across sampled cases,
not uncertainty in the invoiced total. Per-correct intervals need case-level
correctness links. Total costs need linked infrastructure and labor data.
Recovery was not measured. The synthetic charges in
`tests/unit/test_paired_provider_cost.py` serve only to test the join.

## Recall confirmation charges

The [sealed request inventory](../evaluation/recall_confirmation/billing-v2.json)
covers both model arms in the 200-case recall confirmation. Each of the 400
model journals was checked against its local archive seal and result. The
published usage totals and failure counts agree with all 938 terminal calls,
including 73 invalid responses. The digest binds the protocol and the
sorted map of relative journal paths to exact file hashes. No labels enter
this audit.

| Arm | Requests | Invalid responses | Shared request hash | Ambiguous after token counts |
| --- | ---: | ---: | ---: | ---: |
| Single | 421 | 26 | 250 | 18 |
| Graph | 517 | 47 | 250 | 18 |

At most 902 requests have unique request-hash and token-count triples.
The remaining 36 requests cannot be assigned individually using those
fields. No invoice has been supplied. Estimated costs remain separate.

With the private archive on the matching checkout, run
`python -m scripts.recall_billing` to verify the census. Supply
`--scope $ScopePath --invoice $InvoicePath` for an authorized export using
the normalized fields above and the inventory's archive digest. The
reviewer must attest one line per request including any explicit zero
charge. Keep private amounts and linkage records outside Git.

The [reader](../scripts/recall_billing.py) counts a group of identical
triples as covered only when request and invoice multiplicities match.
It leaves all arm bounds unavailable if any group is incomplete or extra.
Otherwise an arm with n calls in a group could have incurred the n lowest
or n highest charges. Sum these extrema across groups. With exactly two
arms, one arm's minimum coincides with the other's maximum. The difference
uses graph minus single. Report an exact arm amount only if the bounds
coincide. This may happen with equal charges even when individual links
remain unknown. These bounds describe attribution ambiguity, not a sampling
confidence interval. They exclude infrastructure, labor and recovery.

## Paired RCAEval case shares

For the primary allocation, supply an independently reviewed scope and a
private breakdown alongside the invoice. Keep these inputs outside Git.

```powershell
python -m scripts.paired_provider_cost --scope $ScopePath --invoice $InvoicePath --case-shares $SharesPath
```

The breakdown is a JSON object with four required fields.

* `schema_version` is `rcaeval-case-shares/1.0.0`.
* `source_sha256` identifies the reviewed case-level source document.
* `allocation` contains the complete FC8 allocation object described above,
  including the receipt, decision, allocation rule and scope bindings.
* `shares` holds exactly 180 rows. Each row contains `case_id`, `arm`
  (`baseline` or `candidate`), `infrastructure_nanousd` and `labor_seconds`.
  Use nonnegative integers and include explicit zeros. Every archived
  holdout case must appear once per arm. Each arm must reconcile both
  amounts to its primary allocation. Input order is immaterial.

Report version 1.1.0 uses the same 10,000 paired bootstrap draws as the
provider comparison. For each case and arm it adds provider, infrastructure
and labor before differencing, preserving correlations between costs.
Labor is carried in units of 1/3,600 nanodollar until display. The field
`total_cost_ci95` gives the 95% interval for the candidate minus baseline
mean difference in nanodollars per attempt and per valid output. All 90
pairs have valid outputs. This interval is conditional on the primary
allocation rule. Use the aggregate report for alternative allocations.

Omit the invoice to check infrastructure and labor separately. Missing or
incomplete invoice matches suppress the combined estimate and interval.
Source digests identify reviewer inputs but cannot establish their truth.
No private shares or invoices were available for the published run.
Recovery outcomes remain unavailable.

## Cost per correct service localization

Only in the isolated evaluator, supply the original RCAEval `cases.parquet`
from the frozen revision. The offline reader verifies the exact bytes against
the source pin before parsing. The index stays outside the runtime, task
export and Git. No network or model calls are made by the report.

```powershell
python -m scripts.paired_provider_cost --evaluator-index $CasesPath
python -m scripts.paired_provider_cost --evaluator-index $CasesPath --scope $ScopePath --invoice $InvoicePath --case-shares $SharesPath
```

The first command reproduced all 90 holdout pairs. The baseline localized
66 services correctly at rank one and the candidate localized 75. Only the
baseline was correct in one pair and only the candidate in ten. Both counts
and both discordant cells must agree with the archived score. No per-case
outcomes or labels appear in the report. This checks the existing result
without reopening the cohort for tuning.

Version 1.2.0 reports `per_correct` by provider, infrastructure, labor and
total. Each arm divides the sum of **all** attempted costs by its number
of correct Top-1 localizations. Each of 10,000 draws (seed 20261222) samples
90 paired cases with replacement and recomputes both ratios before taking
the candidate minus baseline difference. The interval uses sorted ranks
250 and 9,750. A zero denominator in either arm leaves the comparison
undefined. A zero denominator in any draw suppresses the interval.

The report requires the index for these paired estimates. Each component
also requires its corresponding reconciled inputs. Without invoices and
shares the verified counts are available and all cost values remain null.
No actual cost or recovery claim follows from synthetic billing tests.

## Lab attribution bounds

Run `python -m scripts.lab_billing` to verify the archived 160-case lab
comparison offline. For private reconciliation use the same normalized
inputs as the aggregate comparison, with the confirmation-v2 archive digest.

```powershell
python -m scripts.lab_billing --scope $ScopePath --invoice $InvoicePath --allocation $AllocationPath
```

The unique join can identify at most 694 of 760 calls. The separate grouped
statement requires one invoice line per request and exact multiplicities
of each request hash and token-count triple, including failed calls. It
does not assign the 66 ambiguous requests individually. Missing or extra
lines suppress the attribution bounds.

For each group, assigning the lowest possible charges to the graph leaves
the highest possible charges for the single model. Reversing this assignment
gives the opposite endpoint. Both endpoints must conserve the invoice total.
The report divides each arm's charges by its own frozen counts before
subtracting single from graph. Both have 160 attempts and valid outputs.
Correct Top-1 counts are 14 for single and 47 for graph. Relative bounds
are unavailable if the single-model baseline can be zero.

Omit the allocation file to examine provider charges alone. A supplied
allocation gives total cost differences for its primary and alternative
scenarios. Recovery outcomes and rules-only provider charges remain unknown.
These ranges quantify attribution uncertainty only. No actual billing data
was available. Tests use synthetic amounts against archived usage.

## Companion development inventory

The [30-pair census](../evaluation/recall_development/companion-billing.json)
covers 155 provider requests. The reader verifies the frozen protocol and
completed ledger in collection mode, checks the sealed event files and
reconciles input tokens, output tokens, failed calls and request counts
against the pinned public aggregate. It does not load scoring labels.

| Arm | Requests | Invalid responses | Shared request hash | Ambiguous after token counts |
| --- | ---: | ---: | ---: | ---: |
| Baseline | 80 | 5 | 39 | 4 |
| Companion | 75 | 8 | 39 | 4 |

At most 147 requests can be linked individually with these fields.
With the matching private archive, run `python -m scripts.recall_billing --companion`.
To reconcile private charges, add `--scope $ScopePath --invoice $InvoicePath`
using this census's archive digest and the normalized format above.
The same multiplicity and conservation rules apply as in the recall
confirmation. The reported difference subtracts baseline from companion.
An incomplete join leaves both arm bounds and the difference unavailable.
No invoice was supplied. The plan-rate estimate remains separate.
