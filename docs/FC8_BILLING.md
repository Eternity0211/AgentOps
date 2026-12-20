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
