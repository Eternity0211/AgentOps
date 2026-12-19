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
