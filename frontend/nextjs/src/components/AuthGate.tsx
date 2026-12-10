"use client";

import { useRouter } from "next/navigation";
import { ReactNode, useEffect, useState } from "react";

import { AuthStatus, getAuthStatus } from "@/lib/auth";

/** Renders children only for a signed-in user; otherwise routes to /setup or /login. */
export function AuthGate({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getAuthStatus()
      .then((result) => {
        if (cancelled) return;
        if (result.setupRequired) {
          router.replace("/setup");
        } else if (!result.authenticated) {
          const next = window.location.pathname + window.location.search;
          router.replace(`/login?next=${encodeURIComponent(next)}`);
        } else {
          setStatus(result);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [router]);

  if (error) {
    return (
      <main className="auth-shell">
        <div className="auth-card">
          <h1 className="auth-title">Can&apos;t reach MPM</h1>
          <p className="auth-error">{error}</p>
          <p className="auth-hint">Check that the API is running, then reload this page.</p>
        </div>
      </main>
    );
  }

  if (!status) {
    return (
      <main className="auth-shell">
        <p className="auth-hint">Loading…</p>
      </main>
    );
  }

  return <>{children}</>;
}
