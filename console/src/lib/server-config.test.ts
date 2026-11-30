import { describe, expect, it } from "vitest";

import { resolveInternalApiUrl } from "./server-config";

describe("resolveInternalApiUrl", () => {
  it("uses a loopback default and accepts clean service origins", () => {
    expect(resolveInternalApiUrl(undefined)).toBe("http://127.0.0.1:8000");
    expect(resolveInternalApiUrl(" http://agentops-api:8000 ")).toBe(
      "http://agentops-api:8000",
    );
    expect(resolveInternalApiUrl("https://api.example.test")).toBe(
      "https://api.example.test",
    );
  });

  it.each([
    "not a url",
    "ftp://api.example.test",
    "https://user:secret@api.example.test",
    "https://api.example.test/path",
    "https://api.example.test?tenant=other",
    "https://api.example.test#fragment",
  ])("rejects an unsafe internal API origin: %s", (value) => {
    expect(() => resolveInternalApiUrl(value)).toThrow(
      /AGENTOPS_INTERNAL_API_URL/,
    );
  });
});
