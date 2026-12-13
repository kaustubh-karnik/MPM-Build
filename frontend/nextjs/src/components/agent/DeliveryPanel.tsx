"use client";

import { useEffect, useState } from "react";

import { RichText } from "@/components/agent/RichText";
import {
  AgentSession,
  DeliveryInfo,
  GATE_LABEL,
  PROOF_LABEL,
  PublishPreview,
  PullRequestFeedback,
  TaskInfo,
  TaskReview,
  TestRunSummary,
  agentApi,
} from "@/lib/agent";

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function counts(run: TestRunSummary | null): string {
  if (!run) return "no test command";
  if (run.passed != null)
    return `${run.passed} passed, ${run.failed ?? 0} failed`;
  return run.outcome ?? "unknown";
}

function ReviewResult({ review }: { review: TaskReview }) {
  if (review.status !== "done")
    return <p className="auth-hint">Not reviewed: {review.reason}</p>;
  const met = review.requirements.filter((r) => r.status === "met").length;
  const open = review.requirements.filter((r) => r.status !== "met");
  const unmet = open.some((r) => r.status === "not_met");
  return (
    <details
      className="task-card__review"
      open={unmet || review.findings.some((f) => f.severity === "high")}
    >
      <summary>
        Reviewer{review.model ? ` (${review.model})` : ""}: {met} of {review.requirements.length} requirements met,{" "}
        {review.findings.length || "no"} finding
        {review.findings.length === 1 ? "" : "s"}
      </summary>
      {review.declined && (
        <p className="auth-hint">
          The agent saw these points and left the code as it is. Its last
          message says why.
        </p>
      )}
      <ul>
        {[...open, ...review.requirements.filter((r) => r.status === "met")].map((r) => (
          <li key={r.requirement}>
            <span
              className={`llm-badge llm-badge--${r.status === "met" ? "yes" : r.status === "not_met" ? "no" : "unknown"}`}
            >
              {r.status === "met" ? "Met" : r.status === "not_met" ? "Not met" : "Unclear"}
            </span>{" "}
            {r.requirement}
            {r.status !== "met" && r.reason && <span className="auth-hint"> {r.reason}</span>}
          </li>
        ))}
        {review.findings.map((f) => (
          <li key={`${f.file}:${f.line}:${f.reason}`}>
            <span className={`llm-badge llm-badge--${f.severity === "high" ? "no" : "unknown"}`}>
              {f.severity}
            </span>{" "}
            <code>
              {f.file}
              {f.line ? `:${f.line}` : ""}
            </code>{" "}
            {f.reason}
          </li>
        ))}
      </ul>
    </details>
  );
}

/** Where a task came from, how it's going, and what the verification gate said. */
export function TaskSummary({
  task,
  sessionId,
}: {
  task: TaskInfo;
  /** Only in the workspace: a recorded benchmark has no file to download. */
  sessionId?: string;
}) {
  const gate = task.gate;
  const source = task.source;
  const sourceLabel =
    source?.kind === "github_issue"
      ? `Issue #${source.number}`
      : source?.kind === "jira"
        ? source.key
        : "Task";
  return (
    <div
      className={`task-card task-card--${gate ? GATE_LABEL[gate.verdict].tone : "unknown"}`}
    >
      <p className="task-card__line">
        <strong>{sourceLabel}</strong>
        {source?.url && (
          <a
            className="task-card__link"
            href={source.url}
            target="_blank"
            rel="noreferrer"
          >
            open ↗
          </a>
        )}
        <span className="composer__spacer" />
        {gate?.verdict === "passed" && task.state === "working" ? (
          <span className="llm-badge llm-badge--unknown">
            Checking the review…
          </span>
        ) : gate ? (
          <span
            className={`llm-badge llm-badge--${GATE_LABEL[gate.verdict].tone}`}
          >
            {GATE_LABEL[gate.verdict].label}
          </span>
        ) : (
          <span className="llm-badge llm-badge--unknown">
            {task.state === "baseline"
              ? "Running the tests first…"
              : "Working…"}
          </span>
        )}
      </p>
      {gate?.reason && <p className="task-card__reason">{gate.reason}</p>}
      <p className="auth-hint">
        Before: {counts(task.baseline)}
        {gate?.after && <> · after: {counts(gate.after)}</>}
        {task.rounds > 0 && (
          <>
            {" "}
            · {task.rounds} recovery round{task.rounds === 1 ? "" : "s"}
          </>
        )}
      </p>
      {gate?.verdict === "passed" && (gate.clean || gate.proof) && (
        <p className="task-card__evidence">
          {gate.clean && (
            <span className={`llm-badge llm-badge--${gate.clean.status === "passed" ? "yes" : "unknown"}`} title={gate.clean.reason}>
              {gate.clean.status === "passed" ? "Passed in a clean environment" : "No clean check"}
            </span>
          )}
          {gate.proof && PROOF_LABEL[gate.proof.level] && (
            <span className={`llm-badge llm-badge--${PROOF_LABEL[gate.proof.level]?.tone}`} title={gate.proof.reason}>
              {PROOF_LABEL[gate.proof.level]?.label}
            </span>
          )}
        </p>
      )}
      {gate?.verdict === "passed" && gate.proof && gate.proof.level !== "not_applicable" && (
        <p className="auth-hint">{gate.proof.reason}</p>
      )}
      {gate?.newFailures && gate.newFailures.length > 0 && (
        <p className="auth-error">
          Now failing: {gate.newFailures.slice(0, 8).join(", ")}
        </p>
      )}
      {gate?.warnings?.map((w) => (
        <p key={w} className="task-card__warning">
          ⚠ {w}.{w.startsWith("Flaky") ? "" : " Review the test changes before publishing."}
        </p>
      ))}
      {gate?.risks?.map((r) => (
        <p key={`${r.kind}:${r.path}`} className="task-card__warning">
          ⚠ {r.message}:{" "}
          <code>
            {r.path}
            {r.line ? `:${r.line}` : ""}
          </code>
        </p>
      ))}
      {gate?.review && <ReviewResult review={gate.review} />}
      {sessionId && task.hasEvidence && task.state === "done" && (
        <a
          className="task-card__link"
          href={agentApi.evidenceUrl(sessionId)}
          download
        >
          Download the evidence file
        </a>
      )}
    </div>
  );
}

function PublishForm({
  session,
  onPublished,
}: {
  session: AgentSession;
  onPublished: () => void;
}) {
  const [preview, setPreview] = useState<PublishPreview | null>(null);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [commitMessage, setCommitMessage] = useState("");
  const [draft, setDraft] = useState(false);
  const [showBody, setShowBody] = useState<"edit" | "preview">("preview");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);

  useEffect(() => {
    setPreview(null);
    agentApi
      .publishPreview(session.id)
      .then((p) => {
        setPreview(p);
        setTitle(p.title);
        setBody(p.body);
        setCommitMessage(p.commitMessage);
      })
      .catch((err) => setError(errorText(err)));
  }, [session.id]);

  async function publish() {
    setBusy(true);
    setError(null);
    try {
      const result = await agentApi.publish(session.id, {
        title,
        body,
        commitMessage,
        draft,
      });
      setWarnings(result.warnings);
      onPublished();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  if (!preview) return <p className="auth-hint">{error ?? "Preparing…"}</p>;
  const update = Boolean(preview.existingPr);
  const blocked = preview.problems.length > 0;

  return (
    <div className="publish">
      <p className="auth-hint">
        {update ? "Pushes the new commits to" : "Pushes"}{" "}
        <code className="rt-inline">{preview.branch}</code> to{" "}
        <strong>{preview.repo ?? "—"}</strong>
        {update ? (
          <>
            {" "}
            and updates{" "}
            <a href={preview.existingPr!.url} target="_blank" rel="noreferrer">
              #{preview.existingPr!.number}
            </a>
            .
          </>
        ) : (
          <>
            {" "}
            and opens a pull request into{" "}
            <code className="rt-inline">{preview.base}</code>. Nothing is
            force-pushed.
          </>
        )}
      </p>
      {preview.problems.map((p) => (
        <p key={p} className="auth-error">
          {p}
        </p>
      ))}
      {preview.warnings.map((w) => (
        <p key={w} className="task-card__warning">
          ⚠ {w}
        </p>
      ))}
      {preview.files.length > 0 && (
        <details>
          <summary className="auth-hint">
            {preview.files.length} file{preview.files.length === 1 ? "" : "s"}{" "}
            changed
            {preview.uncommitted && " · uncommitted changes will be committed"}
          </summary>
          <ul className="publish__files">
            {preview.files.map((f) => (
              <li key={f.path}>
                <code>{f.path}</code>{" "}
                <span className="diff-add">+{f.additions}</span>{" "}
                <span className="diff-del">-{f.deletions}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {preview.uncommitted && (
        <label className="auth-label">
          Commit message
          <textarea
            className="auth-input drawer__mono"
            rows={3}
            value={commitMessage}
            onChange={(e) => setCommitMessage(e.target.value)}
          />
        </label>
      )}
      {!update && (
        <>
          <label className="auth-label">
            Pull request title
            <input
              className="auth-input"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
          <div className="auth-label">
            <div className="tabs">
              <button
                type="button"
                className={`tab ${showBody === "preview" ? "tab--active" : ""}`}
                onClick={() => setShowBody("preview")}
              >
                Description
              </button>
              <button
                type="button"
                className={`tab ${showBody === "edit" ? "tab--active" : ""}`}
                onClick={() => setShowBody("edit")}
              >
                Edit
              </button>
            </div>
            {showBody === "edit" ? (
              <textarea
                className="auth-input drawer__mono"
                rows={14}
                value={body}
                onChange={(e) => setBody(e.target.value)}
              />
            ) : (
              <div className="publish__body">
                <RichText text={body} />
              </div>
            )}
          </div>
          <label className="auth-check">
            <input
              type="checkbox"
              checked={draft}
              onChange={(e) => setDraft(e.target.checked)}
            />{" "}
            Open as a draft
          </label>
        </>
      )}
      {error && <p className="auth-error">{error}</p>}
      {warnings.map((w) => (
        <p key={w} className="task-card__warning">
          ⚠ {w}
        </p>
      ))}
      <div className="llm-actions">
        <button
          type="button"
          className="auth-button"
          disabled={busy || blocked}
          onClick={() => void publish()}
        >
          {busy
            ? "Publishing…"
            : update
              ? "Push update"
              : draft
                ? "Create draft pull request"
                : "Create pull request"}
        </button>
      </div>
    </div>
  );
}

function ReviewFeedback({
  session,
  onAddressed,
}: {
  session: AgentSession;
  onAddressed: () => void;
}) {
  const [feedback, setFeedback] = useState<PullRequestFeedback | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    setError(null);
    agentApi
      .pullRequest(session.id)
      .then((f) => {
        setFeedback(f);
        setSelected(
          new Set(f.comments.filter((c) => !c.handled).map((c) => c.id)),
        );
      })
      .catch((err) => setError(errorText(err)));
  };
  useEffect(load, [session.id]); // eslint-disable-line react-hooks/exhaustive-deps

  async function address() {
    setBusy(true);
    try {
      await agentApi.addressComments(session.id, Array.from(selected));
      onAddressed();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  const toggle = (id: string) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSelected(next);
  };

  if (!feedback)
    return <p className="auth-hint">{error ?? "Loading the pull request…"}</p>;
  const open = feedback.comments.filter((c) => !c.handled).length;
  return (
    <div className="review">
      <p className="task-card__line">
        <a href={feedback.url} target="_blank" rel="noreferrer">
          <strong>#{feedback.number}</strong>
        </a>
        <span
          className={`llm-badge llm-badge--${feedback.state === "open" ? "yes" : "unknown"}`}
        >
          {feedback.draft ? "draft" : feedback.state}
        </span>
        <span className="composer__spacer" />
        <button
          type="button"
          className="llm-button llm-button--ghost"
          onClick={load}
        >
          Refresh
        </button>
      </p>
      {feedback.comments.length === 0 && (
        <p className="auth-hint">No review comments yet.</p>
      )}
      {feedback.comments.map((c) => (
        <label
          key={c.id}
          className={`review__comment ${c.handled ? "review__comment--handled" : ""}`}
        >
          <input
            type="checkbox"
            checked={selected.has(c.id)}
            onChange={() => toggle(c.id)}
          />
          <span>
            <span className="auth-hint">
              @{c.author}
              {c.path
                ? ` on ${c.path}${c.line ? `:${c.line}` : ""}`
                : c.kind === "review"
                  ? ` · review (${c.state?.toLowerCase()})`
                  : ""}
              {c.handled && " · sent to the agent"}
            </span>
            <RichText text={c.body} />
          </span>
        </label>
      ))}
      {error && <p className="auth-error">{error}</p>}
      {feedback.comments.length > 0 && (
        <div className="llm-actions">
          <button
            type="button"
            className="auth-button"
            disabled={busy || selected.size === 0}
            onClick={() => void address()}
          >
            {busy
              ? "Sending…"
              : `Ask the agent to address ${selected.size} comment${selected.size === 1 ? "" : "s"}`}
          </button>
          {open === 0 && (
            <span className="auth-hint">
              All comments have been sent to the agent.
            </span>
          )}
        </div>
      )}
      <p className="auth-hint">
        The agent works on the same branch. Review its changes, then push the
        update below.
      </p>
    </div>
  );
}

/** Publishing and pull request follow-up for one session. Everything here is a user click; the agent never pushes. */
export function DeliveryDrawer({
  session,
  delivery,
  onClose,
  onChanged,
}: {
  session: AgentSession;
  delivery: DeliveryInfo | null;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [version, setVersion] = useState(0);
  const hasPr = Boolean(delivery?.prNumber);
  return (
    <div className="drawer" onClick={onClose}>
      <div className="drawer__panel" onClick={(e) => e.stopPropagation()}>
        <div className="llm-card__header">
          <h2 className="settings-page__title">
            {hasPr
              ? `Pull request #${delivery!.prNumber}`
              : "Create pull request"}
          </h2>
          <button
            type="button"
            className="llm-icon-button"
            onClick={onClose}
            aria-label="Close"
          >
            ✕
          </button>
        </div>
        {hasPr && (
          <section>
            <h3 className="settings-page__subtitle">Review</h3>
            <ReviewFeedback
              key={version}
              session={session}
              onAddressed={() => {
                onChanged();
                onClose();
              }}
            />
          </section>
        )}
        <section>
          {hasPr && <h3 className="settings-page__subtitle">Push changes</h3>}
          <PublishForm
            key={`${version}-${session.status}`}
            session={session}
            onPublished={() => {
              setVersion((n) => n + 1);
              onChanged();
            }}
          />
        </section>
      </div>
    </div>
  );
}
