import { expect, test } from "@playwright/test";

test("completes production OIDC, tenant RBAC, API query, and logout", async ({
  page,
}) => {
  await page.goto("/sign-in");
  await page.getByLabel("Tenant ID").fill("tenant-acceptance");
  await page
    .getByRole("button", { name: "Continue with identity provider" })
    .click();

  await expect(page).toHaveURL(/\/$/);
  await expect(
    page.getByText("viewer-acceptance", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("tenant-acceptance", { exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Approvals" })).toHaveCount(0);

  const authorization = await page.evaluate(async () => {
    const session = await fetch("/api/v1/session");
    const incidents = await fetch("/api/v1/incidents");
    const approvals = await fetch("/api/v1/approvals");
    return {
      sessionStatus: session.status,
      sessionBody: await session.json(),
      incidentsStatus: incidents.status,
      approvalsStatus: approvals.status,
    };
  });
  expect(authorization).toEqual({
    sessionStatus: 200,
    sessionBody: {
      actor_id: "viewer-acceptance",
      tenant_id: "tenant-acceptance",
      roles: ["VIEWER"],
      permissions: ["audit:read", "evidence:read", "incident:read"],
    },
    incidentsStatus: 200,
    approvalsStatus: 403,
  });

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/sign-in$/);
  const anonymousStatus = await page.evaluate(async () =>
    fetch("/api/v1/session").then((response) => response.status),
  );
  expect(anonymousStatus).toBe(401);
});
