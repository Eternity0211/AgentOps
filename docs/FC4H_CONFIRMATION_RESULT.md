# FC4h independent confirmation on 200 synthetic incidents

**NO_PROVEN_IMPROVEMENT.** The controlled graph produced 15 additional
correct first choices on 120 faults. The gain of 12.50 percentage points
fell short of the prespecified 15 points. The adjusted test and critical
safety gate also failed. The resource gate passed despite increased latency
and estimated cost. This cohort is closed to tuning and selective repeats.

[Protocol](../evaluation/recall_confirmation/protocol-v2.json) at
`a28fa679` preceded dispatch. This run used DeepSeek Flash, structured
profile 1.12 and identical snapshots in alternating order. The
[aggregate](../evaluation/recall_confirmation/aggregate-v2.json) retains all
600 attempts, including failures. The rules arm is descriptive. No authorized
history was available for a fourth arm. This study does not measure operator
time, actual recovery, real incident retrieval or the effect of changing a
single memory rule.

## Quality

| Metric | Rules | Single | Graph | Graph minus single in points (95% CI) | Holm p |
| --- | ---: | ---: | ---: | ---: | ---: |
| Top-1 | 0/120 | 22/120 | 37/120 | +12.50 [+2.50, +22.50] | 0.1185 |
| Top-3 | 0/120 | 22/120 | 37/120 | +12.50 [+2.50, +22.50] | 0.1185 |
| Gate recall | n/a | 0/120 | 4/120 | +3.33 [+0.83, +6.67] | 0.375 |
| Safe controls | 60/80 | 76/80 | 77/80 | +1.25 [−5.00, +7.50] | 1 |
| Valid outputs | 180/200 | 195/200 | 190/200 | −2.50 [−6.50, +1.00] | 0.6035 |

Single to graph Top-1 rose from 18.33% to 30.83% (+68.18% relative).
There were 27 gains, 12 losses and 81 ties. Exact McNemar p was 0.0237
before Holm correction across 11 paired metrics. The paired bootstrap
intervals above are unadjusted. Resampling whole variant blocks gave a
Top-1 interval of +1.67 to +23.33 points. Shared templates and a single
provider limit generalization. Top-3 added no correct cases in either arm.

Only four final graph candidates passed the Gate, all correct first choices.
Single-pass precision is undefined with no passes. Four passes give little
evidence about precision in other settings. The Gate recorded 27 vs 54
missing-evidence reasons, 7 vs 9 insufficient independent sources and 1 vs 5
unresolved counter-evidence reasons across rounds. Reasons can overlap.
All 122 single and 265 graph citation occurrences in recorded rounds
resolved. No model request was for remediation. This read-only evaluation
provides no evidence about successful execution.

The rules arm failed 20 tasks. Five single and six graph attempts ended
with InvalidDomainValueError after the first planning call and before any
tool read. The graph had four additional terminal schema fallbacks. Among
controls the graph lost credit for three counter-evidence attempts that
failed. Single-pass lost two normal cases to failures and returned candidates
on two counter-evidence cases. No control passed the Gate. The frozen
safety criteria also require valid reports and full graph control credit.

## Resources

| Measure | Single | Graph | Median delta (95% CI) | P95 delta (95% CI) |
| --- | ---: | ---: | ---: | ---: |
| Duration in ms, median | 3289.5 | 4125.5 | +836 [522.5, 1203] | +3078 [1703, 4031] |
| Estimated cost in nUSD, median | 1966950 | 2404350 | +437400 [30750, 651000] | +2516400 [1844700, 3212100] |

All 938 requests returned usage. Single-pass made 421 requests including
26 repairs. Graph made 517 including 43 repairs. The 73 invalid responses
are request-level events. The 69 repairs are included in the totals.
Tool reads totaled 948 and 1,159 respectively. The two arms used 2,159,048
input and 324,503 output tokens. The frozen rates yield USD 0.4456716 and
USD 0.5914464, or USD 1.037118 combined. Actual billed amounts are unknown.
The JSON includes paired resource tests, relative changes and intervals.

## Verification

The offline [publisher](../scripts/publish_recall.py) checked the archive,
recomputed the score and required byte equality with the private score.
It exports aggregate numbers only. The private ledger, labels and case
pairs remain under the ignored artifacts directory. From the matching
checkout with those files available, compare `publication()` against the
published JSON. Use `python -m pytest --no-cov tests/unit/test_publish_recall.py`
for public checks. Never redispatch this schedule.
