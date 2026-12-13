"use client";

import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";

import { ChatPanel } from "@/components/agent/ChatPanel";
import {
  ChangesView,
  FileTree,
  FileViewer,
  TerminalView,
  TestsView,
} from "@/components/agent/CodePanel";
import { DeliveryDrawer, TaskSummary } from "@/components/agent/DeliveryPanel";
import { ProjectSettingsPanel } from "@/components/agent/ProjectSettingsPanel";
import { TasksPanel } from "@/components/agent/TasksPanel";
import {
  AgentEvent,
  AgentSession,
  CheckpointInfo,
  MODE_INFO,
  Mode,
  Project,
  STATUS_LABEL,
  TimelineState,
  agentApi,
  applyEvents,
  cacheHitRate,
  emptyTimeline,
  subscribeEvents,
} from "@/lib/agent";
import { llmApi } from "@/lib/llm";

interface ModelOption {
  id: string;
  label: string;
}

function useTimeline(sessionId: string | null) {
  const [timeline, setTimeline] = useState<TimelineState>(emptyTimeline);
  const [epoch, setEpoch] = useState(0);
  const queue = useRef<AgentEvent[]>([]);

  useEffect(() => {
    setTimeline(emptyTimeline());
    queue.current = [];
    if (!sessionId) return;
    // Batch events into one state update per frame-ish; streaming produces many.
    const flush = setInterval(() => {
      if (!queue.current.length) return;
      const batch = queue.current;
      queue.current = [];
      setTimeline((state) => applyEvents(state, batch));
    }, 60);
    const close = subscribeEvents(sessionId, 0, (event) =>
      queue.current.push(event),
    );
    return () => {
      clearInterval(flush);
      close();
    };
  }, [sessionId, epoch]);

  useEffect(() => {
    if (timeline.needsReload) setEpoch((n) => n + 1);
  }, [timeline.needsReload]);

  return { timeline, reload: () => setEpoch((n) => n + 1) };
}

function CheckpointMenu({
  session,
  onRewound,
}: {
  session: AgentSession;
  onRewound: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<CheckpointInfo[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open)
      agentApi
        .checkpoints(session.id)
        .then(setItems)
        .catch((err: Error) => setError(err.message));
  }, [open, session.id]);

  const rewind = async (checkpoint: CheckpointInfo, conversation: boolean) => {
    const what = conversation
      ? "the code and the conversation"
      : "the code only (the conversation is kept)";
    if (
      !window.confirm(
        `Rewind ${what} to checkpoint ${checkpoint.number} (${checkpoint.label})?`,
      )
    )
      return;
    try {
      await agentApi.rewind(session.id, checkpoint.id, true, conversation);
      setOpen(false);
      onRewound();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="menu">
      <button
        type="button"
        className="llm-button llm-button--ghost"
        onClick={() => setOpen(!open)}
      >
        Checkpoints
      </button>
      {open && (
        <div className="menu__panel">
          {error && <p className="auth-error">{error}</p>}
          {items.length === 0 && (
            <p className="auth-hint">No checkpoints yet.</p>
          )}
          {[...items].reverse().map((c) => (
            <div key={c.id} className="menu__item">
              <p>
                <strong>#{c.number}</strong> {c.label}
                <span className="auth-hint">
                  {" "}
                  · {new Date(c.createdAt + "Z").toLocaleTimeString()}
                </span>
              </p>
              <div className="llm-actions">
                <button
                  type="button"
                  className="llm-button llm-button--ghost"
                  onClick={() => void rewind(c, false)}
                >
                  Rewind code
                </button>
                <button
                  type="button"
                  className="llm-button llm-button--ghost"
                  onClick={() => void rewind(c, true)}
                >
                  Code + chat
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function Workspace() {
  const params = useParams<{ id: string }>();
  const search = useSearchParams();
  const router = useRouter();
  const projectId = params.id;
  const sessionId = search.get("session");

  const [project, setProject] = useState<Project | null>(null);
  const [sessions, setSessions] = useState<AgentSession[]>([]);
  const [session, setSession] = useState<AgentSession | null>(null);
  const [models, setModels] = useState<ModelOption[]>([]);
  const [center, setCenter] = useState<"changes" | "file">("changes");
  const [bottom, setBottom] = useState<"terminal" | "tests" | null>("terminal");
  const [openPath, setOpenPath] = useState<string | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  const [showDelivery, setShowDelivery] = useState(false);
  const [startTab, setStartTab] = useState<"session" | "tasks">("session");
  const [newDraft, setNewDraft] = useState("");
  const [newMode, setNewMode] = useState<Mode | "">("");
  const [error, setError] = useState<string | null>(null);
  const { timeline, reload } = useTimeline(sessionId);

  const selectSession = useCallback(
    (id: string | null) =>
      router.replace(
        id ? `/projects/${projectId}?session=${id}` : `/projects/${projectId}`,
      ),
    [router, projectId],
  );

  const loadSessions = useCallback(async () => {
    try {
      setSessions(await agentApi.sessions(projectId));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [projectId]);

  useEffect(() => {
    agentApi
      .project(projectId)
      .then(setProject)
      .catch((err: Error) => setError(err.message));
    void loadSessions();
    llmApi
      .providers()
      .then((providers) =>
        setModels(
          providers
            .filter((p) => p.enabled)
            .flatMap((p) =>
              p.models
                .filter((m) => m.enabled)
                .map((m) => ({ id: m.id, label: `${p.name} / ${m.modelId}` })),
            ),
        ),
      )
      .catch(() => undefined);
  }, [projectId, loadSessions]);

  // Keep the session record (title, cost, mode) fresh whenever its status changes.
  useEffect(() => {
    if (!sessionId) {
      setSession(null);
      return;
    }
    agentApi
      .session(sessionId)
      .then(setSession)
      .catch((err: Error) => setError(err.message));
  }, [
    sessionId,
    timeline.status,
    timeline.delivery?.pushedCommit,
    timeline.task?.state,
  ]);

  useEffect(() => {
    if (timeline.status) void loadSessions();
  }, [timeline.status, loadSessions]);

  const startSession = async () => {
    if (!project) return;
    setError(null);
    try {
      const created = await agentApi.createSession(project.id, {
        message: newDraft.trim() || undefined,
        mode: newMode || undefined,
      });
      setNewDraft("");
      await loadSessions();
      selectSession(created.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const deleteSession = async (target: AgentSession) => {
    if (
      !window.confirm(
        `Delete session "${target.title}"? Its worktree is removed; the branch ${target.branch} is kept if it has commits.`,
      )
    )
      return;
    try {
      await agentApi.deleteSession(target.id);
      if (target.id === sessionId) selectSession(null);
      await loadSessions();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const openFile = (path: string) => {
    setOpenPath(path);
    setCenter("file");
  };

  if (!project) {
    return <p className="auth-hint ws-pad">{error ?? "Loading project…"}</p>;
  }

  const status = (timeline.status ?? session?.status) || "idle";
  const locked = status === "running" || status === "queued";
  const task = timeline.task ?? session?.task ?? null;
  const delivery = timeline.delivery ?? session?.delivery ?? null;

  return (
    <div className="ws">
      <header className="ws__top">
        <Link href="/projects" className="projects__brand">
          ◈ MPM
        </Link>
        <span className="ws__crumb">/</span>
        <span className="ws__project">{project.name}</span>
        <span className="llm-badge llm-badge--unknown">
          {project.baseBranch}
        </span>
        <span className="composer__spacer" />
        <button
          type="button"
          className="llm-button llm-button--ghost"
          onClick={() => setShowSettings(true)}
        >
          Project settings
        </button>
        <Link href="/settings/models" className="llm-button llm-button--ghost">
          Models
        </Link>
        <Link
          href="/settings/integrations"
          className="llm-button llm-button--ghost"
        >
          Integrations
        </Link>
      </header>

      <aside className="ws__left">
        <div className="ws__section-head">
          <span>Sessions</span>
          <button
            type="button"
            className="llm-icon-button"
            title="New session"
            onClick={() => selectSession(null)}
          >
            +
          </button>
        </div>
        <div className="session-list">
          {sessions.map((s) => (
            <div
              key={s.id}
              className={`session-row ${s.id === sessionId ? "session-row--active" : ""}`}
            >
              <button
                type="button"
                className="session-row__main"
                onClick={() => selectSession(s.id)}
              >
                <span className={`status-dot status-dot--${s.status}`} />
                <span className="session-row__title">{s.title}</span>
                {s.kind === "task" && (
                  <span className="session-row__tag">task</span>
                )}
                {s.delivery?.prNumber && (
                  <span className="session-row__tag">
                    #{s.delivery.prNumber}
                  </span>
                )}
              </button>
              <button
                type="button"
                className="session-row__delete"
                title="Delete session"
                onClick={() => void deleteSession(s)}
              >
                ✕
              </button>
            </div>
          ))}
          {sessions.length === 0 && (
            <p className="auth-hint ws-pad">No sessions yet.</p>
          )}
        </div>
        {session && (
          <>
            <div className="ws__section-head">
              <span>Files</span>
            </div>
            <FileTree
              session={session}
              version={timeline.filesVersion}
              selected={openPath}
              onSelect={openFile}
            />
          </>
        )}
      </aside>

      {!sessionId && (
        <main className="ws__start">
          <div className="start-card">
            <div className="tabs">
              <button
                type="button"
                className={`tab ${startTab === "session" ? "tab--active" : ""}`}
                onClick={() => setStartTab("session")}
              >
                New session
              </button>
              <button
                type="button"
                className={`tab ${startTab === "tasks" ? "tab--active" : ""}`}
                onClick={() => setStartTab("tasks")}
              >
                Tasks
              </button>
            </div>
            {startTab === "tasks" ? (
              <TasksPanel
                project={project}
                onOpenSession={(id) => selectSession(id)}
                onQueued={() => void loadSessions()}
              />
            ) : (
              <>
                <h1 className="settings-page__title">
                  New session in {project.name}
                </h1>
                <p className="auth-hint">
                  MPM creates a branch from{" "}
                  <code className="rt-inline">{project.baseBranch}</code> in its
                  own worktree, works there, runs your tests, and shows you the
                  diff. Your checkout is never changed.
                </p>
                <textarea
                  className="auth-input composer__input"
                  rows={5}
                  autoFocus
                  placeholder="e.g. Checkout totals are wrong when a coupon is applied. Find the cause, fix it and make sure the tests pass."
                  value={newDraft}
                  onChange={(e) => setNewDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && (e.metaKey || e.ctrlKey))
                      void startSession();
                  }}
                />
                <div className="composer__row">
                  <select
                    className="auth-input llm-days"
                    value={newMode}
                    onChange={(e) => setNewMode(e.target.value as Mode | "")}
                  >
                    <option value="">
                      Mode: project default (
                      {MODE_INFO[project.defaultMode].label})
                    </option>
                    {(Object.keys(MODE_INFO) as Mode[]).map((m) => (
                      <option key={m} value={m}>
                        {MODE_INFO[m].label}: {MODE_INFO[m].help}
                      </option>
                    ))}
                  </select>
                  <span className="composer__spacer" />
                  <button
                    type="button"
                    className="auth-button"
                    onClick={() => void startSession()}
                  >
                    {newDraft.trim() ? "Start" : "Start empty session"}
                  </button>
                </div>
                {error && <p className="auth-error">{error}</p>}
              </>
            )}
          </div>
        </main>
      )}

      {sessionId && session && (
        <>
          <main className="ws__center">
            <div className="tabs ws__tabs">
              <button
                type="button"
                className={`tab ${center === "changes" ? "tab--active" : ""}`}
                onClick={() => setCenter("changes")}
              >
                Changes
              </button>
              <button
                type="button"
                className={`tab ${center === "file" ? "tab--active" : ""}`}
                onClick={() => setCenter("file")}
                disabled={!openPath}
              >
                {openPath ? openPath.split("/").pop() : "File"}
              </button>
            </div>
            <div className="ws__center-body">
              {center === "changes" ? (
                <ChangesView
                  session={session}
                  version={timeline.filesVersion}
                  locked={locked}
                  onOpenFile={openFile}
                />
              ) : openPath ? (
                <FileViewer
                  session={session}
                  path={openPath}
                  version={timeline.filesVersion}
                />
              ) : null}
            </div>
            <div
              className={`ws__bottom ${bottom ? "" : "ws__bottom--collapsed"}`}
            >
              <div className="tabs ws__tabs">
                <button
                  type="button"
                  className={`tab ${bottom === "terminal" ? "tab--active" : ""}`}
                  onClick={() =>
                    setBottom(bottom === "terminal" ? null : "terminal")
                  }
                >
                  Terminal{" "}
                  {timeline.terminal.some((t) => t.state === "running") && (
                    <span className="spinner" />
                  )}
                </button>
                <button
                  type="button"
                  className={`tab ${bottom === "tests" ? "tab--active" : ""}`}
                  onClick={() => setBottom(bottom === "tests" ? null : "tests")}
                >
                  Tests
                  {timeline.tests.length > 0 && (
                    <span
                      className={`llm-badge llm-badge--${timeline.tests[timeline.tests.length - 1].outcome === "passed" ? "yes" : "no"}`}
                    >
                      {timeline.tests[timeline.tests.length - 1].outcome}
                    </span>
                  )}
                </button>
              </div>
              {bottom === "terminal" && (
                <TerminalView entries={timeline.terminal} />
              )}
              {bottom === "tests" && <TestsView runs={timeline.tests} />}
            </div>
          </main>

          <section className="ws__right">
            <div className="session-head">
              <div className="session-head__title">
                <span className={`status-dot status-dot--${status}`} />
                <strong>{session.title}</strong>
              </div>
              <p className="auth-hint session-head__meta">
                {STATUS_LABEL[status]} ·{" "}
                <code className="rt-inline">{session.branch}</code>
                {timeline.usage || session.costUsd ? (
                  <>
                    {" "}
                    ·{" "}
                    {(
                      (timeline.usage?.input ?? session.inputTokens) +
                      (timeline.usage?.output ?? session.outputTokens)
                    ).toLocaleString()}{" "}
                    tokens
                    {(timeline.usage?.cost ?? session.costUsd) > 0 &&
                      ` · $${(timeline.usage?.cost ?? session.costUsd).toFixed(4)}`}
                  </>
                ) : null}
                {timeline.usage && timeline.usage.window > 0 && (
                  <>
                    {" "}
                    · context{" "}
                    {Math.round(
                      (timeline.usage.context / timeline.usage.window) * 100,
                    )}
                    %
                  </>
                )}
                {(cacheHitRate(timeline.usage) ?? 0) > 0 && (
                  <span title="Share of prompt tokens served from the provider's prompt cache: cheaper and faster than uncached input.">
                    {" "}
                    · cache{" "}
                    {Math.round((cacheHitRate(timeline.usage) ?? 0) * 100)}%
                  </span>
                )}
              </p>
              <div className="session-head__controls">
                <select
                  className="auth-input llm-days"
                  value={session.mode}
                  title={MODE_INFO[session.mode].help}
                  onChange={async (e) =>
                    setSession(
                      await agentApi.updateSession(session.id, {
                        mode: e.target.value as Mode,
                      }),
                    )
                  }
                >
                  {(Object.keys(MODE_INFO) as Mode[]).map((m) => (
                    <option key={m} value={m}>
                      {MODE_INFO[m].label}
                    </option>
                  ))}
                </select>
                <select
                  className="auth-input llm-days session-head__model"
                  value={session.modelRef ?? ""}
                  onChange={async (e) =>
                    setSession(
                      await agentApi.updateSession(session.id, {
                        modelRef: e.target.value,
                      }),
                    )
                  }
                >
                  <option value="">Main role (with fallbacks)</option>
                  {models.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                </select>
                <CheckpointMenu session={session} onRewound={reload} />
                <button
                  type="button"
                  className={`llm-button ${delivery?.prNumber ? "llm-button--ghost" : ""}`}
                  disabled={locked}
                  title={
                    locked
                      ? "Wait for the agent to finish"
                      : "Push this branch and open a pull request (always your click)"
                  }
                  onClick={() => setShowDelivery(true)}
                >
                  {delivery?.prNumber
                    ? `PR #${delivery.prNumber}`
                    : "Create PR"}
                </button>
              </div>
              {task && <TaskSummary task={task} sessionId={session.id} />}
            </div>
            <ChatPanel
              session={session}
              timeline={timeline}
              onSend={async (text) => {
                setSession(await agentApi.sendMessage(session.id, text));
              }}
              onDecide={async (approvalId, decision, always, note) => {
                await agentApi.decide(
                  session.id,
                  approvalId,
                  decision,
                  always,
                  note,
                );
              }}
              onCancel={async () => {
                await agentApi.cancel(session.id);
              }}
              onResume={async () => {
                await agentApi.resume(session.id);
              }}
            />
          </section>
        </>
      )}

      {showDelivery && session && (
        <DeliveryDrawer
          session={session}
          delivery={delivery}
          onClose={() => setShowDelivery(false)}
          onChanged={() => {
            agentApi
              .session(session.id)
              .then(setSession)
              .catch(() => undefined);
            void loadSessions();
          }}
        />
      )}

      {showSettings && (
        <ProjectSettingsPanel
          project={project}
          onClose={() => setShowSettings(false)}
          onSaved={(saved) => {
            setProject(saved);
            setShowSettings(false);
          }}
          onDeleted={() => router.replace("/projects")}
        />
      )}
    </div>
  );
}

export default function WorkspacePage() {
  return (
    <Suspense fallback={<p className="auth-hint ws-pad">Loading…</p>}>
      <Workspace />
    </Suspense>
  );
}
