# Production control-plane verification v1

The December 3, 2026 run used clean revision `cb735205ae13773a2dbab876bba129d8ee9a9502`.
The [summary](../verification/production-control-plane/v1/summary.json) binds the
[sanitized observations](../verification/production-control-plane/v1/acceptance.txt) and
[runtime versions](../verification/production-control-plane/v1/versions.json) by SHA-256.

From that revision, install the locked Python and console dependencies and Playwright Chromium
as described in [deployment](PRODUCTION_DEPLOYMENT.md#reproducible-local-browser-acceptance).
Run the complete build and acceptance with Docker Desktop available:

```text
uv run --frozen python scripts/run_production_acceptance.py
```

The run built both images and brought up the ten-service production deployment. PostgreSQL
migration exited successfully, API and Worker were healthy, and Chromium passed one case in
36.8 seconds as reported by Playwright. The case exercised HTTPS Authorization Code + PKCE,
signed token verification through JWKS, PostgreSQL-backed Viewer membership, and the Next.js
session/API boundary. Incidents returned 200, approvals returned 403, and session lookup after
logout returned 401. A separate check found zero containers, networks, or volumes with the
acceptance project label, and the credential/output directory was absent. The sanitized transcript
preserves the runner's success marker; the shell exit status was not retained in this capture.

The preceding P14D1 regression checks included 141 focused Python tests, four PostgreSQL
integration cases, 333 console unit tests, and 14 regular browser tests. Formatting, lint,
type checks, console build, and Compose contract checks passed. One earlier Compose run stopped
at Grafana readiness and cleaned up. The rehearsal uses a local synthetic identity provider.
External IdP configuration and MFA, production load, and a live model/tool provider are outside
the evidence. The deployed Worker was ready, but the default image does not claim investigation
jobs without a trusted runtime composition. Recovery mutation is disabled.

## Manual browser acceptance

1. Configure the deployment's public HTTPS console origin and register `/auth/callback` with the
   deployment-owned OIDC provider. Provision a Viewer membership as described in
   [production identity](PRODUCTION_IDENTITY.md) and start the
   [production topology](PRODUCTION_DEPLOYMENT.md).
2. In an ordinary browser, open the console origin, select sign-in, and authenticate with the
   Viewer account. Confirm the browser returns to the console and the incident list loads.
3. Open the browser's Network panel and verify the incident request returns 200. An attempt to
   retrieve approvals with the same session must return 403.
4. Sign out. Reopen the console and verify it asks for sign-in again. The prior session must
   receive 401 when checked after logout. Keep credentials and session data out of screenshots.

## Validate the published record

```text
uv run --frozen python scripts/record_production_verification.py cb735205ae13773a2dbab876bba129d8ee9a9502 verification/production-control-plane/v1
```

For a new record, put the sanitized `acceptance.txt` and `versions.json` in a new version
directory, run the script with `--write --checkout <clean-tested-checkout>`, and pass the new
revision and directory. The checkout must be clean and at the named commit. The generator
refuses to overwrite an existing summary.
