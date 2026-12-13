export interface AuthUser {
  id: string;
  email: string;
  displayName: string | null;
  isAdmin: boolean;
}

export interface AuthStatus {
  setupRequired: boolean;
  setupTokenRequired: boolean;
  authenticated: boolean;
  user: AuthUser | null;
}

async function errorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const body = await response.json();
    const message = body?.detail?.message ?? body?.detail ?? body?.message;
    if (typeof message === "string" && message) {
      return message;
    }
    if (Array.isArray(body?.detail) && body.detail[0]?.msg) {
      return String(body.detail[0].msg);
    }
  } catch {
    // non-JSON error body
  }
  return fallback;
}

export async function getAuthStatus(): Promise<AuthStatus> {
  const response = await fetch("/api/auth/status", { cache: "no-store" });
  if (!response.ok) {
    throw new Error(await errorMessage(response, `MPM backend is not reachable (HTTP ${response.status}).`));
  }
  return (await response.json()) as AuthStatus;
}

async function postJson(path: string, body: unknown, fallback: string): Promise<AuthUser> {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    throw new Error(await errorMessage(response, fallback));
  }
  return (await response.json()) as AuthUser;
}

export function completeSetup(email: string, password: string, displayName: string, setupToken: string): Promise<AuthUser> {
  return postJson("/api/auth/setup", { email, password, displayName, setupToken }, "Could not create the account.");
}

export function login(email: string, password: string): Promise<AuthUser> {
  return postJson("/api/auth/login", { email, password }, "Sign-in failed.");
}

export async function logout(): Promise<void> {
  await fetch("/api/auth/logout", { method: "POST" });
}

/** Only allow same-site relative redirects after login (no open redirects). */
export function safeNextPath(raw: string | null): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//") || raw.startsWith("/\\")) {
    return "/projects";
  }
  return raw;
}
