"use client";

import { useCallback, useEffect, useState } from "react";

import {
  GitHubIssue,
  JiraIssue,
  MODE_INFO,
  Mode,
  NewTaskSource,
  Project,
  QueueItem,
  agentApi,
} from "@/lib/agent";

type SourceKind = "manual" | "github_issue" | "jira";

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

const QUEUE_LABEL: Record<QueueItem["status"], string> = {
  queued: "Waiting",
  started: "Started",
  failed: "Couldn't start",
  cancelled: "Cancelled",
};

/** Start autonomous tasks: from a description, GitHub issues or Jira tickets. They run one at a time. */
export function TasksPanel({
  project,
  onOpenSession,
  onQueued,
}: {
  project: Project;
  onOpenSession: (sessionId: string) => void;
  onQueued: () => void;
}) {
  const [kind, setKind] = useState<SourceKind>("manual");
  const [text, setText] = useState("");
  const [instructions, setInstructions] = useState("");
  const [mode, setMode] = useState<Mode | "">("");
  const [budget, setBudget] = useState("");
  const [issues, setIssues] = useState<GitHubIssue[] | null>(null);
  const [labels, setLabels] = useState("");
  const [jiraQuery, setJiraQuery] = useState("");
  const [tickets, setTickets] = useState<JiraIssue[] | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadQueue = useCallback(() => {
    agentApi
      .tasks(project.id)
      .then(setQueue)
      .catch(() => undefined);
  }, [project.id]);

  useEffect(() => {
    loadQueue();
    const timer = setInterval(loadQueue, 5000);
    return () => clearInterval(timer);
  }, [loadQueue]);

  const loadIssues = () => {
    setError(null);
    setIssues(null);
    agentApi
      .githubIssues(project.id, labels.trim() || undefined)
      .then(setIssues)
      .catch((err) => {
        setIssues([]);
        setError(errorText(err));
      });
  };

  const searchJira = () => {
    setError(null);
    setTickets(null);
    agentApi
      .jiraSearch(jiraQuery)
      .then(setTickets)
      .catch((err) => {
        setTickets([]);
        setError(errorText(err));
      });
  };

  useEffect(() => {
    setPicked(new Set());
    setError(null);
    if (kind === "github_issue" && issues === null) loadIssues();
    if (kind === "jira" && tickets === null) searchJira();
  }, [kind]); // eslint-disable-line react-hooks/exhaustive-deps

  const toggle = (id: string) => {
    const next = new Set(picked);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setPicked(next);
  };

  const sources = (): NewTaskSource[] => {
    if (kind === "manual")
      return text.trim() ? [{ kind: "manual", text: text.trim() }] : [];
    if (kind === "github_issue")
      return Array.from(picked).map((n) => ({
        kind: "github_issue",
        number: Number(n),
      }));
    return Array.from(picked).map((key) => ({ kind: "jira", key }));
  };

  async function start() {
    const list = sources();
    if (!list.length) return;
    setBusy(true);
    setError(null);
    try {
      await agentApi.createTasks(project.id, {
        sources: list,
        instructions: instructions.trim() || undefined,
        mode: mode || undefined,
        budgetUsd: budget.trim() ? Number(budget) : undefined,
      });
      setText("");
      setPicked(new Set());
      loadQueue();
      onQueued();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  const count = sources().length;
  const hasGitHubRemote = Boolean(
    project.remoteUrl && /github|git@/.test(project.remoteUrl),
  );

  return (
    <div className="tasks">
      <p className="auth-hint">
        A task runs on its own: MPM runs the tests first, lets the agent work in
        a fresh branch from the latest{" "}
        <code className="rt-inline">{project.baseBranch}</code>, then runs the
        tests again and checks nothing new broke. Tasks run one at a time. When
        one is done, review it and click <strong>Create pull request</strong>.
      </p>
      <div className="tabs">
        <button
          type="button"
          className={`tab ${kind === "manual" ? "tab--active" : ""}`}
          onClick={() => setKind("manual")}
        >
          Describe it
        </button>
        <button
          type="button"
          className={`tab ${kind === "github_issue" ? "tab--active" : ""}`}
          onClick={() => setKind("github_issue")}
          disabled={!hasGitHubRemote}
          title={hasGitHubRemote ? "" : "The project has no GitHub remote"}
        >
          GitHub issues
        </button>
        <button
          type="button"
          className={`tab ${kind === "jira" ? "tab--active" : ""}`}
          onClick={() => setKind("jira")}
        >
          Jira
        </button>
      </div>

      {kind === "manual" && (
        <textarea
          className="auth-input composer__input"
          rows={5}
          placeholder="e.g. The CSV export drops rows with a comma in the name. Fix it and add a test."
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      )}

      {kind === "github_issue" && (
        <div className="picker">
          <div className="composer__row">
            <input
              className="auth-input"
              placeholder="Filter by labels, e.g. bug,good first issue"
              value={labels}
              onChange={(e) => setLabels(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && loadIssues()}
            />
            <button
              type="button"
              className="llm-button llm-button--ghost"
              onClick={loadIssues}
            >
              Load
            </button>
          </div>
          {issues === null && <p className="auth-hint">Loading issues…</p>}
          {issues?.length === 0 && !error && (
            <p className="auth-hint">No open issues match.</p>
          )}
          {issues?.map((issue) => (
            <label key={issue.number} className="picker__row">
              <input
                type="checkbox"
                checked={picked.has(String(issue.number))}
                onChange={() => toggle(String(issue.number))}
              />
              <span className="picker__key">#{issue.number}</span>
              <span className="picker__title">{issue.title}</span>
              {issue.labels.slice(0, 3).map((l) => (
                <span key={l} className="llm-badge llm-badge--unknown">
                  {l}
                </span>
              ))}
            </label>
          ))}
        </div>
      )}

      {kind === "jira" && (
        <div className="picker">
          <div className="composer__row">
            <input
              className="auth-input"
              placeholder="Search text, an issue key, or JQL (empty: your open tickets)"
              value={jiraQuery}
              onChange={(e) => setJiraQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && searchJira()}
            />
            <button
              type="button"
              className="llm-button llm-button--ghost"
              onClick={searchJira}
            >
              Search
            </button>
          </div>
          {tickets === null && <p className="auth-hint">Searching…</p>}
          {tickets?.length === 0 && !error && (
            <p className="auth-hint">No tickets found.</p>
          )}
          {tickets?.map((t) => (
            <label key={t.key} className="picker__row">
              <input
                type="checkbox"
                checked={picked.has(t.key)}
                onChange={() => toggle(t.key)}
              />
              <span className="picker__key">{t.key}</span>
              <span className="picker__title">{t.title}</span>
              {t.status && (
                <span className="llm-badge llm-badge--unknown">{t.status}</span>
              )}
            </label>
          ))}
        </div>
      )}

      {kind !== "manual" && (
        <label className="auth-label">
          Instructions for every task (optional; replaces the default
          &quot;reproduce, fix, test, summarise&quot;)
          <textarea
            className="auth-input"
            rows={2}
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
          />
        </label>
      )}

      <div className="composer__row">
        <select
          className="auth-input llm-days"
          value={mode}
          onChange={(e) => setMode(e.target.value as Mode | "")}
        >
          <option value="">Mode: Auto (default for tasks)</option>
          {(Object.keys(MODE_INFO) as Mode[]).map((m) => (
            <option key={m} value={m}>
              {MODE_INFO[m].label}: {MODE_INFO[m].help}
            </option>
          ))}
        </select>
        <input
          className="auth-input tasks__budget"
          type="number"
          min={0}
          step={0.5}
          placeholder="Budget $ (optional)"
          value={budget}
          onChange={(e) => setBudget(e.target.value)}
        />
        <span className="composer__spacer" />
        <button
          type="button"
          className="auth-button"
          disabled={busy || count === 0}
          onClick={() => void start()}
        >
          {busy
            ? "Queueing…"
            : count > 1
              ? `Start ${count} tasks`
              : "Start task"}
        </button>
      </div>
      {error && <p className="auth-error">{error}</p>}

      {queue.length > 0 && (
        <div className="queue">
          <h3 className="settings-page__subtitle">Queue</h3>
          {queue.map((item) => (
            <div key={item.id} className="queue__row">
              <span
                className={`llm-badge llm-badge--${item.status === "failed" ? "no" : item.status === "started" ? "yes" : "unknown"}`}
              >
                {QUEUE_LABEL[item.status]}
              </span>
              <span className="queue__title" title={item.error ?? undefined}>
                {item.title}
              </span>
              {item.sessionId && (
                <button
                  type="button"
                  className="llm-button llm-button--ghost"
                  onClick={() => onOpenSession(item.sessionId!)}
                >
                  Open
                </button>
              )}
              {item.status === "queued" && (
                <button
                  type="button"
                  className="llm-button llm-button--ghost"
                  onClick={async () => {
                    await agentApi
                      .cancelTask(item.id)
                      .catch((err) => setError(errorText(err)));
                    loadQueue();
                  }}
                >
                  Cancel
                </button>
              )}
              {item.error && (
                <p className="auth-error queue__error">{item.error}</p>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
