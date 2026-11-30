const CSRF_COOKIE = "__Host-agentops_csrf";

export function readCookie(
  name: string,
  cookie = document.cookie,
): string | null {
  for (const part of cookie.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) {
      const value = rest.join("=");
      return value ? decodeURIComponent(value) : null;
    }
  }
  return null;
}

export function csrfHeaders(cookie?: string): Record<string, string> {
  const token = readCookie(CSRF_COOKIE, cookie);
  if (!token || token.length < 32 || token.length > 512) {
    throw new Error("A valid CSRF token is required");
  }
  return { "X-CSRF-Token": token };
}

export async function logoutBrowserSession(): Promise<void> {
  const response = await fetch("/auth/logout", {
    method: "POST",
    credentials: "include",
    headers: { Accept: "application/json", ...csrfHeaders() },
  });
  if (!response.ok) {
    throw new Error(`Logout request failed (${response.status})`);
  }
}
