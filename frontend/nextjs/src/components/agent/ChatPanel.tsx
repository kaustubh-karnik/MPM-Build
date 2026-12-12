"use client";

import { KeyboardEvent, useEffect, useRef, useState } from "react";

import { UnifiedDiff } from "@/components/agent/DiffView";
import { RichText } from "@/components/agent/RichText";
import {
  AgentSession,
  MEMORY_SECTIONS,
  MemorySection,
  MemorySuggestion,
  STATUS_LABEL,
  TimelineItem,
  TimelineState,
  ToolItem,
  agentApi,
  describeTool,
} from "@/lib/agent";

const ACTIVE = new Set(["queued", "running"]);

function ToolCard({ item }: { item: ToolItem }) {
  const [open, setOpen] = useState(false);
  const outputRef = useRef<HTMLPreElement>(null);
  const diff = typeof item.data?.diff === "string" ? (item.data.diff as string) : "";
  const syntaxError = typeof item.data?.syntaxError === "string" ? (item.data.syntaxError as string) : "";
  const steps = item.steps ?? [];
  const isShell = ["run_command", "run_tests", "setup"].includes(item.name);
  const live = item.state === "running" && isShell;

  useEffect(() => {
    if (live && outputRef.current) outputRef.current.scrollTop = outputRef.current.scrollHeight;
  }, [item.output, live]);

  return (
    <div className={`tool-card tool-card--${item.state}`}>
      <button type="button" className="tool-card__head" onClick={() => setOpen(!open)}>
        <span className="tool-card__icon">{item.state === "running" ? "◌" : item.state === "done" ? "✓" : "✗"}</span>
        <span className="tool-card__title">{describeTool(item)}</span>
        {item.summary && <span className="tool-card__summary">{item.summary}</span>}
        <span className="tool-card__chevron">{open ? "▾" : "▸"}</span>
      </button>
      {syntaxError && <pre className="tool-card__lint">Syntax check failed: {syntaxError}</pre>}
      {steps.length > 0 && (
        <ol className="subagent-steps">
          {steps.map((step) => (
            <li key={step.callId} className={`subagent-steps__item subagent-steps__item--${step.state}`}>
              <span className="tool-card__icon">{step.state === "running" ? "◌" : step.state === "done" ? "✓" : "✗"}</span>
              <span>{describeTool(step)}</span>
              {step.summary && <span className="tool-card__summary">{step.summary}</span>}
            </li>
          ))}
        </ol>
      )}
      {diff && !open && <UnifiedDiff text={diff} />}
      {(open || live) && (
        <div className="tool-card__body">
          {open && Object.keys(item.args).length > 0 && !isShell && (
            <pre className="tool-card__args">{JSON.stringify(item.args, null, 2)}</pre>
          )}
          {isShell && (item.output || item.state === "running") && (
            <pre ref={outputRef} className="tool-card__output">
              {item.output || "…"}
            </pre>
          )}
          {open && diff && <UnifiedDiff text={diff} />}
          {open && !isShell && !diff && item.content && <pre className="tool-card__output">{item.content}</pre>}
          {open && isShell && item.state !== "running" && !item.output && item.content && (
            <pre className="tool-card__output">{item.content}</pre>
          )}
        </div>
      )}
    </div>
  );
}

function ApprovalCard({
  item,
  onDecide,
}: {
  item: Extract<TimelineItem, { kind: "approval" }>;
  onDecide: (approvalId: string, decision: "approve" | "deny", always: boolean, note?: string) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const command = typeof item.args.command === "string" ? item.args.command : null;
  const act = async (decision: "approve" | "deny", always = false) => {
    setBusy(true);
    try {
      await onDecide(item.approvalId, decision, always, note || undefined);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className={`approval-card ${item.decision ? "approval-card--decided" : ""}`}>
      <p className="approval-card__title">
        {item.decision ? (item.decision === "approved" ? "Approved" : "Declined") : "Approval needed"} ·{" "}
        {describeTool(item)}
      </p>
      {command ? <pre className="approval-card__command">{command}</pre> : <pre className="tool-card__args">{JSON.stringify(item.args, null, 2)}</pre>}
      {!item.decision && (
        <>
          <p className="auth-hint">{item.reason}</p>
          <input
            className="auth-input"
            placeholder="Optional note for the agent (e.g. why you're declining)"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
          <div className="llm-actions">
            <button type="button" className="llm-button" disabled={busy} onClick={() => act("approve")}>
              Approve
            </button>
            <button
              type="button"
              className="llm-button llm-button--ghost"
              disabled={busy}
              onClick={() => act("approve", true)}
              title="Approve and don't ask again for exactly this in this project"
            >
              Always allow
            </button>
            <button type="button" className="llm-button llm-button--danger" disabled={busy} onClick={() => act("deny")}>
              Decline
            </button>
          </div>
        </>
      )}
    </div>
  );
}

const SOURCE_LABEL: Record<string, string> = {
  agent: "suggested by the agent",
  reflection: "learned from this session",
};

function MemoryCard({ sessionId, suggestion }: { sessionId: string; suggestion: MemorySuggestion }) {
  const [editing, setEditing] = useState(false);
  const [section, setSection] = useState<MemorySection>(suggestion.section);
  const [title, setTitle] = useState(suggestion.title);
  const [body, setBody] = useState(suggestion.body);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [current, setCurrent] = useState(suggestion);
  useEffect(() => setCurrent(suggestion), [suggestion]);

  const decide = async (decision: "accept" | "reject") => {
    setBusy(true);
    setError(null);
    try {
      const edits = decision === "accept" && editing ? { section, title, body } : {};
      const result = await agentApi.decideMemory(sessionId, current.id, { decision, ...edits });
      setCurrent(result.suggestion);
      setEditing(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const decided = current.status !== "pending";
  return (
    <div className={`memory-card ${decided ? `memory-card--${current.status}` : ""}`}>
      <p className="approval-card__title">
        {decided ? (current.status === "accepted" ? "Saved to project memory" : "Memory suggestion dismissed") : "Remember this?"}
        <span className="memory-card__meta">
          {" "}
          · {MEMORY_SECTIONS[current.section] ?? current.section} · {SOURCE_LABEL[current.source] ?? current.source}
          {current.untrusted && " · from untrusted input, check it"}
        </span>
      </p>
      {editing ? (
        <div className="memory-card__edit">
          <select className="auth-input" value={section} onChange={(e) => setSection(e.target.value as MemorySection)}>
            {Object.entries(MEMORY_SECTIONS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          <input className="auth-input" value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} />
          <textarea className="auth-input" rows={3} value={body} maxLength={4000} onChange={(e) => setBody(e.target.value)} />
        </div>
      ) : (
        <>
          <p className="memory-card__title">{current.title}</p>
          <RichText text={current.body} />
          {current.why && !decided && <p className="auth-hint">Why: {current.why}</p>}
        </>
      )}
      {!decided && (
        <>
          <p className="auth-hint">
            Accepting adds it to the repository&apos;s memory file on this session&apos;s branch, so it shows in
            Changes and ships with your commit. Future sessions read it.
          </p>
          <div className="llm-actions">
            <button type="button" className="llm-button" disabled={busy || !title.trim() || !body.trim()} onClick={() => void decide("accept")}>
              {editing ? "Save & accept" : "Accept"}
            </button>
            {!editing && (
              <button type="button" className="llm-button llm-button--ghost" disabled={busy} onClick={() => setEditing(true)}>
                Edit
              </button>
            )}
            <button type="button" className="llm-button llm-button--ghost" disabled={busy} onClick={() => void decide("reject")}>
              Dismiss
            </button>
          </div>
        </>
      )}
      {error && <p className="auth-error">{error}</p>}
    </div>
  );
}

function TimelineEntry({
  sessionId,
  item,
  onDecide,
  onAnswer,
  readOnly,
}: {
  sessionId: string;
  item: TimelineItem;
  onDecide: (approvalId: string, decision: "approve" | "deny", always: boolean, note?: string) => Promise<void>;
  onAnswer: (text: string) => void;
  readOnly?: boolean;
}) {
  if (readOnly && item.kind === "approval") {
    return (
      <div className="approval-card approval-card--decided">
        <p className="approval-card__title">
          {item.decision ? (item.decision === "approved" ? "Approved" : "Declined") : "Approval requested"} · {describeTool(item)}
        </p>
        {item.reason && <p className="auth-hint">{item.reason}</p>}
      </div>
    );
  }
  if (readOnly && item.kind === "memory") {
    return (
      <div className="approval-card approval-card--decided">
        <p className="approval-card__title">
          Memory suggestion · {MEMORY_SECTIONS[item.suggestion.section] ?? item.suggestion.section}
        </p>
        <p>
          <strong>{item.suggestion.title}</strong>
        </p>
        <RichText text={item.suggestion.body} />
      </div>
    );
  }
  switch (item.kind) {
    case "user":
      return (
        <div className="msg msg--user">
          {item.answer && <span className="msg__label">Your answer</span>}
          <RichText text={item.content} />
        </div>
      );
    case "assistant":
      return (
        <div className="msg msg--assistant">
          {item.reasoning && (
            <details className="llm-reasoning">
              <summary>Reasoning</summary>
              {item.reasoning}
            </details>
          )}
          {item.text && <RichText text={item.text} />}
          {item.streaming && <span className="msg__cursor">▍</span>}
        </div>
      );
    case "tool":
      return <ToolCard item={item} />;
    case "approval":
      return <ApprovalCard item={item} onDecide={onDecide} />;
    case "question":
      return (
        <div className="question-card">
          <p className="approval-card__title">Question</p>
          <RichText text={item.question} />
          {!readOnly && !item.answered && item.options.length > 0 && (
            <div className="llm-actions">
              {item.options.map((option) => (
                <button key={option} type="button" className="llm-button llm-button--ghost" onClick={() => onAnswer(option)}>
                  {option}
                </button>
              ))}
            </div>
          )}
        </div>
      );
    case "notice":
      return <p className={`notice notice--${item.tone}`}>{item.text}</p>;
    case "memory":
      return <MemoryCard sessionId={sessionId} suggestion={item.suggestion} />;
    case "checkpoint":
      return (
        <p className="checkpoint-line">
          <span>Checkpoint {item.number}</span> {item.label}
        </p>
      );
  }
}

export function ChatPanel({
  session,
  timeline,
  onSend,
  onDecide,
  onCancel,
  onResume,
  readOnly = false,
}: {
  session: AgentSession;
  timeline: TimelineState;
  onSend: (text: string) => Promise<void>;
  onDecide: (approvalId: string, decision: "approve" | "deny", always: boolean, note?: string) => Promise<void>;
  onCancel: () => Promise<void>;
  onResume: () => Promise<void>;
  /** A recorded run being replayed: no composer, and approvals, questions and memory cards have no actions. */
  readOnly?: boolean;
}) {
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const status = timeline.status ?? session.status;
  const active = ACTIVE.has(status);

  useEffect(() => {
    const list = listRef.current;
    if (list && stick.current) list.scrollTop = list.scrollHeight;
  }, [timeline.items]);

  const send = async (text: string) => {
    const content = text.trim();
    if (!content || sending) return;
    setSending(true);
    setError(null);
    try {
      await onSend(content);
      setDraft("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSending(false);
    }
  };

  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send(draft);
    }
  };

  const placeholder =
    status === "awaiting_input"
      ? "Answer the agent's question…"
      : status === "awaiting_approval"
        ? "Or tell the agent what to do instead (declines the pending request)…"
        : "Describe a bug to fix or a change to make. Enter to send, Shift+Enter for a new line.";

  return (
    <div className="chat">
      {timeline.todos.length > 0 && (
        <div className="todo-list">
          {timeline.todos.map((todo, n) => (
            <p key={n} className={`todo todo--${todo.status}`}>
              <span>{todo.status === "done" ? "☑" : todo.status === "in_progress" ? "◐" : "☐"}</span> {todo.content}
            </p>
          ))}
        </div>
      )}
      <div
        className="chat__list"
        ref={listRef}
        onScroll={(e) => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}
      >
        {timeline.items.length === 0 && !readOnly && (
          <div className="chat__empty">
            <p className="settings-page__subtitle">What should MPM work on?</p>
            <p className="auth-hint">
              It works on branch <code className="rt-inline">{session.branch}</code> in its own worktree. Your
              checkout isn&apos;t touched; you review the changes in the Changes tab.
            </p>
          </div>
        )}
        {timeline.items.map((item) => (
          <TimelineEntry
            key={item.key}
            sessionId={session.id}
            item={item}
            onDecide={onDecide}
            onAnswer={(text) => void send(text)}
            readOnly={readOnly}
          />
        ))}
        {active && (
          <p className="chat__working">
            <span className="spinner" /> {STATUS_LABEL[status as keyof typeof STATUS_LABEL]}
          </p>
        )}
      </div>
      {!readOnly && (
      <div className="composer">
        {(status === "error" || status === "interrupted" || status === "cancelled") && (
          <div className="composer__banner">
            <span>{timeline.statusDetail ?? session.statusDetail ?? STATUS_LABEL[status]}</span>
            <button type="button" className="llm-button llm-button--ghost" onClick={() => void onResume()}>
              Resume
            </button>
          </div>
        )}
        <textarea
          className="auth-input composer__input"
          rows={3}
          value={draft}
          placeholder={placeholder}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKey}
          disabled={active}
        />
        <div className="composer__row">
          {error && <span className="auth-error">{error}</span>}
          <span className="composer__spacer" />
          {active ? (
            <button type="button" className="llm-button llm-button--danger" onClick={() => void onCancel()}>
              Stop
            </button>
          ) : (
            <button type="button" className="llm-button" disabled={!draft.trim() || sending} onClick={() => void send(draft)}>
              Send
            </button>
          )}
        </div>
      </div>
      )}
    </div>
  );
}
