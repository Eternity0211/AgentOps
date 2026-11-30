import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import SignInPage from "./page";

describe("SignInPage", () => {
  it("submits a bounded tenant to the same-origin OIDC login route", () => {
    render(<SignInPage />);
    expect(
      screen.getByRole("heading", { name: "Sign in to AgentOps" }),
    ).toBeVisible();
    const form = screen
      .getByRole("button", { name: "Continue with identity provider" })
      .closest("form");
    expect(form).toHaveAttribute("action", "/auth/login");
    expect(form).toHaveAttribute("method", "get");
    expect(screen.getByLabelText("Tenant ID")).toBeRequired();
    expect(screen.getByText(/never accepts tenant/)).toBeVisible();
  });
});
