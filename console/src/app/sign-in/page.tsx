export default function SignInPage() {
  return (
    <main className="sign-in-page">
      <section aria-labelledby="sign-in-heading" className="sign-in-card">
        <p className="eyebrow">SECURE ACCESS</p>
        <h1 id="sign-in-heading">Sign in to AgentOps</h1>
        <p>
          Authentication is handled by your organization&apos;s identity
          provider. AgentOps verifies your active tenant membership and roles
          after sign-in.
        </p>
        <form action="/auth/login" method="get">
          <label htmlFor="tenant-id">Tenant ID</label>
          <input
            autoComplete="organization"
            id="tenant-id"
            maxLength={128}
            minLength={1}
            name="tenant_id"
            pattern="[A-Za-z0-9][A-Za-z0-9._:-]{0,127}"
            required
          />
          <p id="tenant-help">
            Use the tenant identifier assigned by your AgentOps administrator.
          </p>
          <button type="submit">Continue with identity provider</button>
        </form>
        <p className="security-note">
          AgentOps never accepts tenant or administrator roles from the browser
          or token claims.
        </p>
      </section>
    </main>
  );
}
