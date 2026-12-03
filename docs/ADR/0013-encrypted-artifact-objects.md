# ADR 0013: Encrypted Artifact objects in PostgreSQL

- Status: Accepted
- Date: 2026-12-03

## Context

Production API and Worker processes need access to the same immutable Evidence Artifacts. The
local development store ties payloads to a shared filesystem and explicitly lacks encryption.

## Decision

Provide a bounded encrypted object backend in the existing PostgreSQL deployment. Store only
ciphertext and canonical metadata for each create-only object. Encrypt with AES-256-GCM before
transmitting the object, and authenticate the metadata and key identifier as associated data.
Use a deployment-managed key ring with one active write key and explicit previous read keys.
The [AES-GCM API](https://cryptography.io/en/latest/hazmat/primitives/aead/#cryptography.hazmat.primitives.ciphers.aead.AESGCM)
requires a fresh nonce for every encryption under the same key.

Use a closed `postgres-artifact:v1` locator alongside the existing local locator. SQL reads scope
by Artifact, tenant and Incident after RBAC. Each retrieval authenticates and checks the content
digest and size. The Worker/API database role can read and insert rows. The migration owner
retains deletion authority for a separate retention policy. Expiry blocks retrieval regardless
of the cleanup schedule.

## Consequences

Payload capacity, backup size and retention are part of PostgreSQL capacity planning. Key access
must be restricted to the serving processes and remain separate from database backups. Rotation
uses a new write key and keeps old keys for Artifacts that must remain readable.

## Alternatives

A separate object service would require its own deployment, identity, retention and integration
configuration. The Artifact port still admits that backend if a deployment requires it.

## Verification

Exercise isolated retrieval, duplicate/concurrent creation, key rotation, ciphertext and metadata
tampering, expiry, and runtime-role permissions against PostgreSQL.
