"use client";

import { FormEvent, useEffect, useState } from "react";

import { Integrations, agentApi } from "@/lib/agent";

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function GitHubCard({
  state,
  onChange,
}: {
  state: Integrations["github"];
  onChange: () => void;
}) {
  const [token, setToken] = useState("");
  const [apiUrl, setApiUrl] = useState(
    state.apiUrl && state.apiUrl !== "https://api.github.com"
      ? state.apiUrl
      : "",
  );
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; ok: boolean } | null>(
    null,
  );

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      await agentApi.connectGitHub({
        token: token.trim() || undefined,
        apiUrl: apiUrl.trim() || undefined,
      });
      setToken("");
      onChange();
    } catch (err) {
      setMessage({ text: errorText(err), ok: false });
    } finally {
      setBusy(false);
    }
  }

  async function test() {
    setMessage(null);
    const result = await agentApi
      .testGitHub()
      .catch((err) => ({ ok: false, message: errorText(err) }) as const);
    setMessage(
      result.ok
        ? {
            text: `Token works for @${"login" in result ? result.login : ""}.`,
            ok: true,
          }
        : {
            text:
              ("message" in result && result.message) ||
              "The token didn't work.",
            ok: false,
          },
    );
  }

  async function disconnect() {
    if (
      !window.confirm(
        "Disconnect GitHub? MPM forgets the token; existing pull requests are not touched.",
      )
    )
      return;
    await agentApi.disconnectGitHub();
    onChange();
  }

  return (
    <section className="llm-card">
      <div className="llm-card__header">
        <h3 className="llm-card__title">GitHub</h3>
        <span
          className={`llm-badge llm-badge--${state.connected ? "yes" : "unknown"}`}
        >
          {state.connected ? `Connected as @${state.login}` : "Not connected"}
        </span>
      </div>
      <p className="auth-hint">
        Used to clone private repositories, push session branches and open pull
        requests. MPM never pushes on its own: every push and pull request is a
        button you click. The token is stored encrypted and is never shown to
        the agent or the sandbox.
      </p>
      <p className="auth-hint">
        Create a fine-grained personal access token limited to the repositories
        MPM works on, with <strong>Contents</strong>,{" "}
        <strong>Pull requests</strong> and <strong>Issues</strong> set to read
        and write.
      </p>
      <form className="integration-form" onSubmit={save}>
        <label className="auth-label">
          Personal access token
          {state.tokenHint ? ` (saved: ${state.tokenHint})` : ""}
          <input
            className="auth-input"
            type="password"
            autoComplete="off"
            placeholder={
              state.connected
                ? "Leave empty to keep the saved token"
                : "github_pat_…"
            }
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
        </label>
        <label className="auth-label">
          API URL (GitHub Enterprise only)
          <input
            className="auth-input"
            placeholder="https://api.github.com"
            value={apiUrl}
            onChange={(e) => setApiUrl(e.target.value)}
          />
        </label>
        {state.connected && state.scopes && state.scopes.length > 0 && (
          <p className="auth-hint">
            Classic token scopes: {state.scopes.join(", ")}
          </p>
        )}
        <div className="llm-actions">
          <button
            type="submit"
            className="auth-button"
            disabled={busy || (!state.connected && !token.trim())}
          >
            {busy ? "Checking…" : state.connected ? "Save" : "Connect"}
          </button>
          {state.connected && (
            <>
              <button
                type="button"
                className="llm-button llm-button--ghost"
                onClick={() => void test()}
              >
                Test
              </button>
              <button
                type="button"
                className="llm-button llm-button--danger"
                onClick={() => void disconnect()}
              >
                Disconnect
              </button>
            </>
          )}
        </div>
        {message && (
          <p className={message.ok ? "auth-hint" : "auth-error"}>
            {message.text}
          </p>
        )}
      </form>
    </section>
  );
}

function JiraCard({
  state,
  onChange,
}: {
  state: Integrations["jira"];
  onChange: () => void;
}) {
  const [url, setUrl] = useState(state.url ?? "");
  const [email, setEmail] = useState(state.email ?? "");
  const [token, setToken] = useState("");
  const [jql, setJql] = useState(state.defaultJql ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await agentApi.connectJira({
        url: url.trim(),
        email: email.trim() || undefined,
        token: token.trim() || undefined,
        defaultJql: jql.trim() || undefined,
      });
      setToken("");
      onChange();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    if (!window.confirm("Disconnect Jira?")) return;
    await agentApi.disconnectJira();
    onChange();
  }

  return (
    <section className="llm-card">
      <div className="llm-card__header">
        <h3 className="llm-card__title">Jira</h3>
        <span
          className={`llm-badge llm-badge--${state.connected ? "yes" : "unknown"}`}
        >
          {state.connected
            ? `Connected${state.account ? ` as ${state.account}` : ""}`
            : "Not connected"}
        </span>
      </div>
      <p className="auth-hint">
        Lets you start tasks from Jira tickets. When MPM opens a pull request
        for a ticket, it adds a comment with the link. Jira Cloud needs your
        email and an API token; Server and Data Center need a personal access
        token only.
      </p>
      <form className="integration-form" onSubmit={save}>
        <label className="auth-label">
          Site URL
          <input
            className="auth-input"
            placeholder="https://your-team.atlassian.net"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
          />
        </label>
        <div className="drawer__row">
          <label className="auth-label">
            Email (Jira Cloud)
            <input
              className="auth-input"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </label>
          <label className="auth-label">
            API token{state.tokenHint ? ` (saved: ${state.tokenHint})` : ""}
            <input
              className="auth-input"
              type="password"
              autoComplete="off"
              placeholder={state.connected ? "Keep the saved token" : ""}
              value={token}
              onChange={(e) => setToken(e.target.value)}
            />
          </label>
        </div>
        <label className="auth-label">
          Default search (JQL) for the task picker
          <input
            className="auth-input drawer__mono"
            placeholder="assignee = currentUser() AND resolution = Unresolved ORDER BY updated DESC"
            value={jql}
            onChange={(e) => setJql(e.target.value)}
          />
        </label>
        <div className="llm-actions">
          <button
            type="submit"
            className="auth-button"
            disabled={
              busy || !url.trim() || (!state.connected && !token.trim())
            }
          >
            {busy ? "Checking…" : state.connected ? "Save" : "Connect"}
          </button>
          {state.connected && (
            <button
              type="button"
              className="llm-button llm-button--danger"
              onClick={() => void disconnect()}
            >
              Disconnect
            </button>
          )}
        </div>
        {error && <p className="auth-error">{error}</p>}
      </form>
    </section>
  );
}

export default function IntegrationsPage() {
  const [state, setState] = useState<Integrations | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () =>
    agentApi
      .integrations()
      .then(setState)
      .catch((err) => setError(errorText(err)));

  useEffect(() => {
    void load();
  }, []);

  return (
    <div className="settings-page">
      <h2 className="settings-page__title">Integrations</h2>
      {error && <p className="auth-error">{error}</p>}
      {!state && !error && <p className="auth-hint">Loading…</p>}
      {state && (
        <div className="llm-card-list">
          <GitHubCard
            key={`gh-${state.github.login ?? ""}`}
            state={state.github}
            onChange={() => void load()}
          />
          <JiraCard
            key={`jira-${state.jira.url ?? ""}`}
            state={state.jira}
            onChange={() => void load()}
          />
        </div>
      )}
    </div>
  );
}
