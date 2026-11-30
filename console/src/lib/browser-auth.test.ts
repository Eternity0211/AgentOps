import { afterEach, describe, expect, it, vi } from "vitest";

import { csrfHeaders, logoutBrowserSession, readCookie } from "./browser-auth";

afterEach(() => vi.unstubAllGlobals());

describe("browser auth", () => {
  it("reads exact cookie names and preserves encoded values", () => {
    expect(readCookie("target", "first=1; target=value%3Dpart; last=3")).toBe(
      "value=part",
    );
    expect(readCookie("missing", "first=1")).toBeNull();
    expect(readCookie("target", "target=")).toBeNull();
  });

  it("creates a bounded CSRF header and rejects missing tokens", () => {
    const token = "x".repeat(32);
    expect(csrfHeaders(`__Host-agentops_csrf=${token}`)).toEqual({
      "X-CSRF-Token": token,
    });
    expect(() => csrfHeaders("")).toThrow(/CSRF/);
    expect(() =>
      csrfHeaders(`__Host-agentops_csrf=${"x".repeat(513)}`),
    ).toThrow(/CSRF/);
  });

  it("logs out with CSRF and redirects only after success", async () => {
    Object.defineProperty(document, "cookie", {
      configurable: true,
      value: `__Host-agentops_csrf=${"x".repeat(32)}`,
    });
    const fetcher = vi
      .fn()
      .mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetcher);
    await logoutBrowserSession();
    expect(fetcher).toHaveBeenCalledWith(
      "/auth/logout",
      expect.objectContaining({
        method: "POST",
        credentials: "include",
        headers: expect.objectContaining({ "X-CSRF-Token": "x".repeat(32) }),
      }),
    );
  });

  it("does not redirect after a failed logout", async () => {
    Object.defineProperty(document, "cookie", {
      configurable: true,
      value: `__Host-agentops_csrf=${"x".repeat(32)}`,
    });
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(null, { status: 401 })),
    );
    await expect(logoutBrowserSession()).rejects.toThrow("(401)");
  });
});
