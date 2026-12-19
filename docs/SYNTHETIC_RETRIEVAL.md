# Synthetic incident retrieval v1

FC5a isolates retrieval mechanics from diagnosis and recovery. This offline corpus
contains authored examples. No real tenant or verified production history is represented.
The [manifest](../evaluation/synthetic_retrieval/v1/manifest.json) binds four files.
The create-only command `python -m evaluation.freeze_synthetic_retrieval` rebuilds them
in an empty output tree. The reproducibility test rebuilds in a temporary directory.

## Design

Each split contains seven fault families, two symptom descriptions per family and two
fictional tenants. Each tenant has fifteen admissible historical summaries across five
families. Three summaries per family receive grades 3 (primary example), 2 (alternative
presentation) and 1 (related mechanism). Other histories receive zero. Grades are
author judgments shared by both phrasings, without independent human review.
Two families lack any relevant history, producing eight empty queries out of 28 per split.

Each query has three same-tenant exact-text distractors. One closes later, one lacks
confirmation, and one is resolved but still open. The second tenant duplicates both
history and distractors under independent identifiers. Each split has 114 records.
Fault families, symptom templates, services and incident identifiers are disjoint
across splits. Repeated tenant variants are correlated and cannot count as independent
samples for generalization. Group uncertainty estimates by family.

## Isolation and next measurement

Give the retrieval process only the selected input file from `inputs/`. Observation
text, service, tenant, current incident and observation time are the only query fields.
The offline generator and `evaluator_only/` judgments stay outside retrieval. The
scorer checks the input digest and opens judgments only after predictions are sealed.
The benchmark must test current-incident rejection separately as a negative control.
No historical result qualifies as evidence about a current incident.

Use development data for ranking choices and abstention thresholds. Freeze those
choices before the first holdout ranking. Report empty-query false matches separately.
The repository's deterministic mock embedding encodes hash bytes and has no learned
semantic representation. A pgvector comparison with that adapter cannot establish
the performance of a trained embedding model.

FC5 remains blocked pending approved, redacted, immutable closed incidents, consent,
retention rules and independent relevance review. Synthetic results cannot satisfy it.

## Retrieval and scoring

Use separate processes and new output paths. The runner reads the pinned input
and manifest only. The scorer validates the input hash, exact query census, ranking
order, threshold, identities and context length before loading the bound judgments.

```text
python -m evaluation.run_synthetic_retrieval --threshold 0.15 --output ranking.json
python -m evaluation.score_synthetic_retrieval --ranking ranking.json --output score.json
```

The lexical baseline uses cosine similarity over binary sets of lowercased
alphanumeric terms. Ties sort by incident ID. A match must be confirmed, closed
strictly before the observation, owned by the same tenant and distinct from the
current incident. A rejected or duplicate ID invalidates the entire proposal even
below threshold. The ranker sees eligible records only. The evaluation never invokes
a diagnosis model. Returned context counts UTF-8 bytes of compact JSON containing
the ID, service, summary and historical trust marker. No results means zero bytes.
Latency includes filtering, ranking, validation and context serialization.

The [development smoke run](../evaluation/results/synthetic-retrieval/v1/development-smoke/score.json)
used an exploratory threshold of 0.15. All 20 answerable queries hit a relevant
history at rank one, yet only 26 of 60 relevant histories were found at both
cutoffs. Mean nDCG@5 was 0.639. All eight empty queries abstained. There were no
failures or unsafe rankings. This is one development observation with repeated
templates and no provider costs. The threshold is still subject to FC5d selection.

Recall and Hit at three and five, MRR and nDCG@5 are macro averages over answerable
queries. All positive grades count for recall. Discounted gain uses (2^grade - 1)
divided by log2(rank + 1). Failed answerable queries contribute zero. Empty queries
form a separate denominator. A failure counts as neither a false match nor a
successful abstention. P95 uses the nearest rank over all queries.

## Development comparison and holdout rules

The [development selection](../evaluation/results/synthetic-retrieval/v1/development/selection.json)
scores 30 configurations over the same 28 queries. All had zero failures and passed
admission checks. The integration replay compares every ranking with PostgreSQL 18
and pgvector 0.8.6, excluding only elapsed times. No diagnosis or reranking model runs.

| Selected method | Lexical weight | Threshold | Recall@5 | Hit@5 | nDCG@5 | Empty false matches |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Lexical | 1 | 0.20 | 0.433 | 1.00 | 0.639 | 0/8 |
| pgvector | 0 | 0.50 | 0.100 | 0.30 | 0.138 | 0/8 |
| Hybrid | 0.75 | 0.15 | 0.500 | 1.00 | 0.701 | 0/8 |

The synthetic adapter fingerprints compact JSON pairs of service and observation
or summary text. It shares the repository's deterministic 16-dimensional vector
generator. A temporary table holds eligible records. The server computes cosine
distance with the same nonnegative similarity cutoff as memory search. This
evaluates the current mock vector and distance mechanism separately from the
production projection lifecycle and RBAC. Hybrid scoring adds weighted lexical
and vector similarities, using zero for negative vector similarity. The common
ranking contract resolves ties by ID. Timings exclude startup and indexing.

Development thresholds were 0.05, 0.10, 0.15, 0.20, 0.30 and 0.50 for each lexical
weight in 0, 0.25, 0.50, 0.75 and 1. Exclude failures and safety violations. Within
each method maximize mean nDCG@5 minus empty-query false-match rate, then Recall@5,
then lexical weight, then threshold. No additional reranker was selected.

The [holdout plan](../evaluation/synthetic_retrieval/v1/plan.json) fixes K=5 and
the three operating points. Publish it before running the create-only comparison
with `python -m evaluation.retrieval_holdout`. Retain every query. Report 95%
percentile intervals over 10,000 paired whole-family bootstrap draws with seed
271828, separately for answerable quality, empty queries and all-query resources.
Compare against lexical retrieval. Report descriptive estimates only given five
answerable and two empty families. Any safety violation or execution failure blocks
acceptance. No positive quality result is required to publish.

## One-time holdout

The [freeze](../evaluation/synthetic_retrieval/v1/plan.json) was published at
`2d3b863b` before opening the split. The [84 rankings](../evaluation/results/synthetic-retrieval/v1/holdout/rankings.json)
cover each of the 28 [queries](../evaluation/synthetic_retrieval/v1/inputs/holdout.json)
exactly once per method. The [scored judgments and intervals](../evaluation/results/synthetic-retrieval/v1/holdout/summary.json)
record all returned grades, paired differences and resource measurements. All methods
passed the zero-failure and zero-safety-violation requirements. This acceptance refers
to execution integrity only.

| Method | Recall@3 and @5 | Hit@3 and @5 | MRR | nDCG@5 | Empty false matches | Empty abstentions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Lexical | 18/60 | 18/20 | 0.90 | 0.500 | 0/8 | 8/8 |
| pgvector | 2/60 | 2/20 | 0.10 | 0.011 | 0/8 | 8/8 |
| Hybrid | 22/60 | 18/20 | 0.90 | 0.512 | 2/8 | 6/8 |

Hybrid gained four relevant records without improving query hit rate. Its paired
Recall@5 difference was +6.67 points (95% interval 0 to +13.33) and the false-match
difference was +25 points (0 to +50). Both intervals include zero. The pgvector
difference in Recall@5 was -26.67 points (-33.33 to -20). This small synthetic
experiment does not justify promoting hybrid or generalizing the mock vector result
to a learned model.

| Method | Median / P95 latency (ms) | Median / P95 context (bytes) |
| --- | ---: | ---: |
| Lexical | 0.109 / 0.240 | 151 / 319 |
| pgvector | 0.930 / 1.655 | 0 / 161 |
| Hybrid | 1.011 / 1.472 | 159 / 464 |

Replay the scoring only with the published archive test in
`tests/unit/test_retrieval_holdout.py`. No new holdout ranking is required.
