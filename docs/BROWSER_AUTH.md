# Browser authentication flow

The production API implements OIDC Authorization Code with PKCE as a server-owned browser flow.
No access token, ID token, Role, or Tenant claim is stored in browser-readable storage.

1. `GET /auth/login?tenant_id=...` validates the requested Tenant identifier, creates independent
   state, transaction, nonce, and PKCE verifier values, stores only the transaction needed for the
   short callback window, and redirects to the configured HTTPS authorization endpoint.
2. The browser receives a Secure, HttpOnly, SameSite=Lax `__Host-agentops_oidc` cookie. The raw
   transaction cookie is not included in the authorization URL; the state parameter is hash-bound
   to the same one-time database record.
3. `GET /auth/callback` atomically consumes that record, exchanges the code over HTTPS, verifies
   signature/issuer/audience/expiry/issued-at/nonce, and resolves `(issuer, subject)` through the
   active AgentOps Tenant membership. A replay, expired transaction, wrong browser, wrong nonce,
   inactive membership, or malformed provider response fails closed.
4. Success creates a random browser session and CSRF token. PostgreSQL stores only their SHA-256
   hashes. The raw session is Secure/HttpOnly/SameSite=Lax; the CSRF cookie is Secure/SameSite=Strict
   and must exactly match `X-CSRF-Token` on every POST, PUT, PATCH, or DELETE request.
5. `POST /auth/logout` requires the same CSRF binding, marks the database session revoked, and
   expires both browser cookies. Disabling the User, Tenant, or membership also invalidates session
   resolution immediately.

Session IDs are opaque and carry no Role data. Every authenticated request reloads the current
active membership, so a browser cannot retain removed authority until cookie expiry. Login
transactions and browser sessions have independently bounded TTLs. Provider redirects are never
followed by server-side HTTP clients; JWKS and token responses have time and byte limits.

Public IdPs use the platform trust store by default. A deployment with a private IdP CA may set
`AGENTOPS_OIDC_CA_FILE` to an absolute, readable 1–1,048,576 byte CA bundle mounted only in the API
container. That trust context is applied only to OIDC token and JWKS clients; it does not alter
PostgreSQL TLS behavior or browser trust. Invalid, missing, relative, empty, or oversized bundles
fail API startup.

Next.js proxies `/auth/*` and `/api/v1/*` to a validated server-only internal API origin. The public
`/sign-in` form starts this flow, anonymous console states link there, authenticated navigation
offers CSRF-protected logout, and Approval mutations attach the CSRF cookie through the required
header. Browser acceptance reaches a real FastAPI `/api/v1/session` through the Next.js proxy in
both desktop and mobile Chromium rather than relying only on mocked network responses.
