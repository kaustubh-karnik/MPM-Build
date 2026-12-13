"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useState } from "react";

import { ProviderWizard } from "@/components/llm/ProviderWizard";
import { completeSetup, getAuthStatus } from "@/lib/auth";
import { LlmModel, Provider, llmApi } from "@/lib/llm";

const MIN_PASSWORD_LENGTH = 10;

/**
 * First-run wizard: 1) admin account, 2) connect an LLM (skippable).
 * Later phases add GitHub and first-project steps here.
 */
export default function SetupPage() {
  const router = useRouter();
  const [ready, setReady] = useState(false);
  const [step, setStep] = useState<1 | 2>(1);
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [tokenRequired, setTokenRequired] = useState(false);
  const [setupToken, setSetupToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    getAuthStatus()
      .then((status) => {
        if (!status.setupRequired) router.replace(status.authenticated ? "/projects" : "/login");
        else {
          setTokenRequired(status.setupTokenRequired);
          setReady(true);
        }
      })
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : String(err));
        setReady(true);
      });
  }, [router]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (password.length < MIN_PASSWORD_LENGTH) {
      setError(`Password must be at least ${MIN_PASSWORD_LENGTH} characters.`);
      return;
    }
    if (password !== confirm) {
      setError("Passwords don't match.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await completeSetup(email, password, displayName, setupToken);
      setStep(2);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
      setSubmitting(false);
    }
  }

  async function onProviderConnected(_provider: Provider, enabled: LlmModel[]) {
    // The first model connected during setup becomes the Main model.
    if (enabled.length) {
      await llmApi.setRole("main", [enabled[0].id]).catch(() => undefined);
    }
    router.replace("/projects");
  }

  if (!ready) {
    return (
      <main className="auth-shell">
        <p className="auth-hint">Loading…</p>
      </main>
    );
  }

  if (step === 2) {
    return (
      <main className="auth-shell">
        <div className="auth-card auth-card--wide">
          <p className="auth-step">Step 2 of 2 · Connect an LLM</p>
          <h1 className="auth-title">Connect a model</h1>
          <p className="auth-hint">
            Pick a cloud provider or a local model server. Keys are encrypted on this server and never sent back to
            the browser. You can add more providers later in Settings → Models.
          </p>
          <ProviderWizard onFinished={onProviderConnected} />
          <button type="button" className="llm-link" onClick={() => router.replace("/projects")}>
            Skip for now
          </button>
        </div>
      </main>
    );
  }

  return (
    <main className="auth-shell">
      <form className="auth-card" onSubmit={handleSubmit}>
        <p className="auth-step">Step 1 of 2 · Admin account</p>
        <h1 className="auth-title">Welcome to MPM</h1>
        <p className="auth-hint">
          Create the admin account for this install. Everyone who uses MPM here signs in, including on localhost.
        </p>
        {tokenRequired && (
          <>
            <label className="auth-label">
              Setup code
              <input
                className="auth-input"
                type="password"
                autoComplete="off"
                value={setupToken}
                onChange={(e) => setSetupToken(e.target.value)}
                required
              />
            </label>
            <p className="auth-hint">
              Printed by <code>make env</code> during the install, and saved as MPM_SETUP_TOKEN in the server&apos;s .env file.
            </p>
          </>
        )}
        <label className="auth-label">
          Name
          <input
            className="auth-input"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            autoComplete="name"
          />
        </label>
        <label className="auth-label">
          Email
          <input
            className="auth-input"
            type="email"
            autoComplete="username"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />
        </label>
        <label className="auth-label">
          Password
          <input
            className="auth-input"
            type="password"
            autoComplete="new-password"
            minLength={MIN_PASSWORD_LENGTH}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </label>
        <label className="auth-label">
          Confirm password
          <input
            className="auth-input"
            type="password"
            autoComplete="new-password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            required
          />
        </label>
        {error && <p className="auth-error">{error}</p>}
        <button className="auth-button" type="submit" disabled={submitting}>
          {submitting ? "Creating account…" : "Create admin account"}
        </button>
      </form>
    </main>
  );
}
