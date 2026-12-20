# Confirmed history preflight

FC4e and FC5f remain blocked on external data. This offline evaluator
performs structural checks only. Use synthetic fixtures for testing.
Keep the four private JSON files outside the repository, runtime,
model context and retrieval stores. No network, ingestion or index write
is part of this command.

Obtain approval from the tenant through an independent trusted channel.
Verify the approver, scope, retention decision, redaction review and consent
against the original records. Verify the resolution of each closed incident,
including its evidence and confirmation references. Confirm that held-out
queries contain only observations available at diagnosis time and that
independent human reviewers judged the full pool. Record stable pseudonymous
actor digests. Automated text checks cannot prove privacy, reviewer identity,
label quality or the absence of answer leakage.

The approved digest must come from that channel. A digest computed locally
from an untrusted bundle provides no authorization. Use lowercase hexadecimal
SHA-256 of exact file bytes. The schemas in
[evaluation/confirmed_history_preflight.py](../evaluation/confirmed_history_preflight.py)
define the fields.

- History is a nonempty JSON array of canonical IncidentMemoryProjection
  exports with unique source and memory IDs, CLOSED state and intact content
  fingerprints. Export with Pydantic TypeAdapter in JSON mode.
- history-queries/1.0.0 contains rows with incident_id, tenant_id, service,
  observed_at and symptoms. Use timezone-aware timestamps. Every query must
  follow the latest projection and be disjoint from the history.
- history-judgments/1.0.0 pins history_sha256 and queries_sha256 and contains
  exactly one review per query in reviews. Each entry binds query_id,
  reviewer_sha256, review_record_sha256 and grades keyed by source incident ID.
  Grades 1 through 3 denote increasing relevance. An empty map explicitly
  records a reviewed no-match query. Missing reviews are rejected.
- history-permission/1.0.0 pins all three files and the consent, redaction,
  retention and per-source resolution records. Scope is one tenant and
  offline-retrieval-evaluation, valid from authorized_from until expires_at
  (exclusive). Reviewer and preparer digests must differ.

Run from the project environment with private paths and the approved digest.

```powershell
python -m evaluation.confirmed_history_preflight --permission $permission --approved-sha256 $approvedDigest --history $history --queries $queries --judgments $judgments
```

Exit 2 indicates rejected inputs. Success prints counts, permission digest,
check and expiry times and STRUCTURAL_CHECKS_PASSED. Keep the receipt private.
Recheck at use and enforce retention and revocation independently. A receipt
does not grant access. Freeze a disjoint holdout, sample size and evaluation
protocol before measuring retrieval. FC5g also requires a controlled diagnosis
comparison after retrieval quality is established.
