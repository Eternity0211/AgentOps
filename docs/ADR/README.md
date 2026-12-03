# Architecture Decision Records

ADRs capture decisions that constrain implementation. Accepted ADRs are immutable; changed decisions receive a new ADR that supersedes the old one.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](0001-agent-boundaries-and-safety-chain.md) | Two decision agents and deterministic safety chain | Accepted |
| [0002](0002-langgraph-and-postgresql-durability.md) | LangGraph orchestration with PostgreSQL durability/queue | Accepted |
| [0003](0003-ground-truth-isolation.md) | Evaluation-only Ground Truth isolation | Accepted |
| [0004](0004-initial-remediation-scope.md) | Allow only typed `rollback_service` mutation initially (clarified by ADR 0005) | Accepted |
| [0005](0005-recovery-action-and-compensation-semantics.md) | Distinguish recovery from separately authorized compensation | Accepted |
| [0006](0006-least-privilege-runtime-boundaries.md) | Separate runtime identities and enforce exact topology allowlists | Accepted |
| [0007](0007-real-model-evaluation-boundaries.md) | Bound local real-model evaluation and distinguish simulated operators | Accepted |
| [0008](0008-evaluation-effect-replay.md) | Commit and verify evaluation effects independently of graph checkpoints | Accepted |
| [0009](0009-bounded-tool-progress-retries.md) | Preserve bounded prior tool attempts when resuming read progress | Accepted |
| [0010](0010-post-core-options-and-queue-cap.md) | Resolve post-core options and cap the current PostgreSQL worker configuration | Accepted |
| [0011](0011-production-identity-and-web-deployment.md) | Production OIDC identity, server-owned tenant roles, and separated web deployment | Accepted |
| [0012](0012-production-diagnosis-plan-replay.md) | Commit production Diagnosis plan effects and verify replay separately from checkpoints | Accepted |
| [0013](0013-encrypted-artifact-objects.md) | Store bounded encrypted production Artifact objects in PostgreSQL | Accepted |

New ADRs use `NNNN-short-title.md` and contain context, decision, consequences, alternatives, and verification.
