function origin(value: string): string {
  let parsed: URL;
  try {
    parsed = new URL(value);
  } catch {
    throw new Error("AGENTOPS_INTERNAL_API_URL must be an HTTP(S) origin");
  }
  if (
    !["http:", "https:"].includes(parsed.protocol) ||
    parsed.username ||
    parsed.password ||
    parsed.search ||
    parsed.hash ||
    parsed.pathname !== "/"
  ) {
    throw new Error("AGENTOPS_INTERNAL_API_URL must be a clean HTTP(S) origin");
  }
  return parsed.origin;
}

export function resolveInternalApiUrl(value: string | undefined): string {
  return origin(value?.trim() || "http://127.0.0.1:8000");
}
