# Immutable Artifact Storage

Phase 3 begins with a framework-independent `ArtifactStorage` port and a local development
adapter. Artifacts keep large or raw payloads outside workflow state while preserving a stable,
auditable reference.

## Metadata contract

Every Artifact has an opaque ID, tenant and Incident ownership, a server-generated locator,
canonical media type, content and metadata schema versions, SHA-256 digest, exact byte size,
UTC creation/expiry timestamps, retention class, redaction status, and encryption status. The
metadata schema is version `1.0.0`. `TRANSIENT` objects require an expiry; `INCIDENT` and `AUDIT`
objects may use an explicit expiry or an administrator-managed lifecycle.

The local adapter stores content by SHA-256 and creates a separate immutable metadata document
for each Artifact ID. A blob is fully written and synchronized under a unique temporary name before
an atomic create-only link publishes it, so a concurrent loser cannot observe a partially written
winner. Reusing an ID is rejected, including concurrent creation. Reusing identical content under a
different ID is safe and deduplicates the content-addressed blob. Reads recompute
both hash and size, so missing or altered bytes fail integrity verification.

## Authorization and path safety

Retrieval requires a validated principal with `evidence:read`, a matching tenant, and the owning
Incident ID. Anonymous, cross-tenant, cross-Incident, expired, missing, and corrupt reads fail
closed. The adapter derives every path from validated opaque IDs and digests; clients cannot
supply a path. The configured root, internal directories, and object paths are containment-checked
and symbolic-link objects are rejected.

The local backend is for development and tests. It does not claim encryption at rest; that fact is
recorded as `encrypted=false`. Ground Truth paths and evaluator credentials are never valid
Artifact roots or runtime inputs.

## Encrypted PostgreSQL objects

The production adapter uses the same port with a `postgres-artifact:v1` locator. It encrypts the
payload before sending it to PostgreSQL and authenticates the metadata and key ID with the payload.
An atomic create-only insert rejects duplicate IDs, including across processes. Retrieval requires
the owning tenant and Incident, checks retention expiry, and verifies the content hash and size.
The default payload limit is 512 KiB. Deployments can configure up to 16 MiB per Artifact.

Keep the 32-byte keys in deployment secrets. Use a fresh key ID and fresh key for new writes
during rotation, and keep the prior keys available for surviving Artifacts. Database backups
contain ciphertext and metadata. The runtime role can read and insert rows. The migration owner
retains purge authority. The expiry policy applies on read and does not schedule tiering or purges.
See [ADR 0013](ADR/0013-encrypted-artifact-objects.md) for the deployment decision.

## Current boundary

Evidence records are now defined separately in the [immutable Evidence model](EVIDENCE_MODEL.md).
Collectors, retention deletion jobs, normalization policy, and HTTP endpoints remain separate
Phase 3 batches. Expiry blocks payload retrieval but does not silently remove immutable metadata
or audit-integrity references.
