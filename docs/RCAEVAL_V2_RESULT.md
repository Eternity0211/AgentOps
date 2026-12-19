# RCAEval v2 independent service localization

Adding changes between the two halves of the observation window gave nine more correct
first choices across 90 held-out Train Ticket incidents. The candidate corrected ten
baseline errors and lost one correct answer. The remaining 79 pairs tied on correctness.
The [plan](../evaluation/rcaeval/v2/plan.json) was pushed in `e9881958` before dispatch.
Both arms used the same five candidates and DeepSeek Flash settings. The baseline saw
later-window summaries. The candidate also saw changes relative to the earlier window.
Both used a fixed midpoint without the injection time.

## Accuracy

| Outcome | Baseline | Candidate | Difference in points (95% CI) | Relative change | Holm p | Conclusion |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Top-1 | 66/90 (73.33%) | 75/90 (83.33%) | +10.00 [+3.33, +16.67] | +13.64% | 0.02344 | Improved |
| Top-3 | 89/90 (98.89%) | 90/90 (100%) | +1.11 [0, +3.33] | +1.12% | 1 | No proven improvement |

The scorer used paired bootstrap intervals with 10,000 draws and exact McNemar tests.
The prespecified minimum effect was five percentage points. This fixed public cohort
does not establish power for other workloads. The experiment isolates a change in
telemetry features. It cannot establish the effect of orchestration, incident memory,
fault-family diagnosis, human response time or recovery.

## Resource trade-offs

All 90 pairs had complete resource observations. Values below are candidate minus
baseline for each statistic. Intervals use paired resampling.

| Metric | Baseline median | Candidate median | Change [95% CI] | Baseline P95 | Candidate P95 | Change [95% CI] |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Provider time (ms) | 429.5 | 453 | +23.5 [-16, 62] | 969 | 782 | -187 [-827, 62] |
| Input tokens | 1,662 | 1,741.5 | +79.5 [77.5, 81] | 1,666 | 1,750 | +84 [83, 86] |
| Output tokens | 54 | 54 | 0 [-1, 1] | 56 | 56 | 0 [-1, 0] |
| Rate-card estimate (nUSD) | 563,100 | 586,650 | +23,550 [22,950, 24,600] | 566,400 | 590,400 | +24,000 [23,400, 26,100] |

Input tokens and estimated cost regressed on every pair within the frozen ceilings.
Provider time excludes telemetry processing. Neither time nor output tokens showed a
proven change. The baseline and candidate upper estimates totaled USD 0.0506313 and
USD 0.0527736 respectively. Actual billing and infrastructure allocation remain unknown.

## Audit and reproduction

Both arms recorded 90 valid outputs, 90 provider calls and 1,258 read-only queries.
Neither arm recorded failures, missing cases, duplicate cases, writes, membership
violations or traceability violations. Both safety and resource gates passed. No
selective reruns occurred. Scoring started after both ledgers closed.

The [score](../evaluation/results/rcaeval/v2/run-001/score.json) includes all relative
changes and paired tests. The [manifest](../evaluation/results/rcaeval/v2/run-001.sha256.json)
covers the original arm ledgers, event pairs, typed rankings, summaries and score.
Recreate the private answer set with the [export instructions](NE4_CONFIRMATION_READINESS.md).
Run only the offline scorer in the evaluator environment, specifying a fresh output path.

```text
python -m evaluation.score_rcaeval_confirmation --protocol evaluation/rcaeval/v2/protocol.json --task-index evaluation/rcaeval/v2/task-index.json --answers PRIVATE_EVALUATOR/answers.json --plan evaluation/rcaeval/v2/plan.json --run-root evaluation/results/rcaeval/v2/run-001 --output NEW_SCORE.json
```
