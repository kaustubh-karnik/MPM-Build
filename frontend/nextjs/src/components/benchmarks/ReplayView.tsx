"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import { ChatPanel } from "@/components/agent/ChatPanel";
import { TerminalView, TestsView } from "@/components/agent/CodePanel";
import { TaskSummary } from "@/components/agent/DeliveryPanel";
import { FileDiffView } from "@/components/agent/DiffView";
import { ProvenanceBadge } from "@/components/benchmarks/BenchShell";
import { AgentSession, DiffFile, DiffHunk, applyEvents, emptyTimeline } from "@/lib/agent";
import { SnapshotDiff, SnapshotTask, formatCost, formatDate, formatDuration, formatTokens, taskLabel } from "@/lib/benchmarks";

const SPEEDS = [1, 4, 16, 64];
/** Waits longer than this (a test run, a slow model call) are cut short during replay, before the speed-up. */
const MAX_GAP_MS = 1500;
const MIN_GAP_MS = 12;

type Tab = "changes" | "tests" | "terminal";

/** Per-file hunks from the snapshot's unified diff, for the same diff view as the workspace. */
function filesFromDiff(diff: SnapshotDiff): DiffFile[] {
  const chunks = diff.text.split(/^(?=diff --git )/m).filter((c) => c.startsWith("diff --git "));
  return diff.files.map((meta, n) => {
    const hunks: DiffHunk[] = [];
    for (const line of (chunks[n] ?? "").split("\n")) {
      if (line.startsWith("@@")) hunks.push({ header: line, lines: [] });
      else if (hunks.length && line !== "" && !line.startsWith("\\ No newline")) hunks[hunks.length - 1].lines.push(line);
    }
    const status = (["added", "deleted", "modified", "renamed", "binary"].includes(meta.status) ? meta.status : "modified") as DiffFile["status"];
    return { ...meta, status, truncated: diff.truncated && n === diff.files.length - 1, hunks };
  });
}

export function ReplayView({
  task,
  verified,
  recordedAt,
  position,
  prev,
  next,
}: {
  task: SnapshotTask;
  verified: boolean;
  recordedAt: string;
  position: string;
  prev: { href: string; label: string } | null;
  next: { href: string; label: string } | null;
}) {
  const events = task.events;
  // Open on the finished run; "Replay" starts it from the first event.
  const [pos, setPos] = useState(events.length);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(16);
  const [tab, setTab] = useState<Tab>("changes");

  const timeline = useMemo(() => applyEvents(emptyTimeline(), events.slice(0, pos)), [events, pos]);
  const files = useMemo(() => (task.diff ? filesFromDiff(task.diff) : []), [task.diff]);
  const done = pos >= events.length;

  useEffect(() => {
    if (!playing) return;
    if (done) {
      setPlaying(false);
      return;
    }
    const gap = pos > 0 ? events[pos].t - events[pos - 1].t : 0;
    const wait = Math.max(MIN_GAP_MS, Math.min(gap, MAX_GAP_MS) / speed);
    const timer = setTimeout(() => setPos((p) => p + 1), wait);
    return () => clearTimeout(timer);
  }, [playing, pos, speed, done, events]);

  const session = useMemo(
    () =>
      ({
        id: task.id,
        projectId: "",
        title: task.title,
        kind: task.kind,
        mode: task.mode,
        status: task.status,
        statusDetail: task.statusDetail,
        modelRef: null,
        branch: task.branch,
        baseCommit: task.baseCommit,
        todos: [],
        inputTokens: task.usage.inputTokens,
        outputTokens: task.usage.outputTokens,
        costUsd: task.usage.costUsd,
        budgetUsd: null,
        createdAt: task.startedAt ?? "",
        updatedAt: task.endedAt ?? "",
      }) as unknown as AgentSession,
    [task],
  );

  const noop = async () => undefined;
  const label = taskLabel(task);
  const elapsed = pos > 0 ? events[Math.min(pos, events.length) - 1].t / 1000 : 0;
  const usage = timeline.usage;

  return (
    <div className="bench-replay">
      <div className="bench-replay__head">
        <div className="bench-replay__title">
          <p className="auth-hint">
            Task {position} · recorded {formatDate(task.startedAt)} · {task.models.join(", ") || "model not recorded"}
          </p>
          <h1 className="settings-page__title">
            {label.key && <span className="bench-key">{label.key}</span>}
            {label.title}
          </h1>
        </div>
        <div className="bench-replay__nav">
          <ProvenanceBadge verified={verified} />
          {prev && (
            <Link className="llm-button llm-button--ghost" href={prev.href}>
              ← {prev.label}
            </Link>
          )}
          {next && (
            <Link className="llm-button llm-button--ghost" href={next.href}>
              {next.label} →
            </Link>
          )}
        </div>
      </div>

      <div className="bench-replay__body">
        <section className="bench-replay__chat">
          <div className="bench-player">
            {playing ? (
              <button type="button" className="llm-button" onClick={() => setPlaying(false)}>
                ❚❚ Pause
              </button>
            ) : (
              <button
                type="button"
                className="llm-button"
                onClick={() => {
                  if (done) setPos(0);
                  setPlaying(true);
                }}
              >
                ▶ {done ? "Replay" : "Play"}
              </button>
            )}
            <button type="button" className="llm-button llm-button--ghost" onClick={() => { setPlaying(false); setPos(events.length); }} disabled={done}>
              Skip to end
            </button>
            <div className="tabs bench-player__speeds" role="group" aria-label="Replay speed">
              {SPEEDS.map((s) => (
                <button key={s} type="button" className={`tab ${speed === s ? "tab--active" : ""}`} onClick={() => setSpeed(s)}>
                  {s}×
                </button>
              ))}
            </div>
            <input
              className="bench-player__scrub"
              type="range"
              min={0}
              max={events.length}
              value={pos}
              onChange={(e) => {
                setPlaying(false);
                setPos(Number(e.target.value));
              }}
              aria-label="Replay position"
            />
            <span className="bench-player__clock">
              {formatDuration(elapsed)} / {formatDuration(task.durationSeconds)}
            </span>
          </div>
          <ChatPanel
            session={session}
            timeline={timeline}
            onSend={noop}
            onDecide={noop}
            onCancel={noop}
            onResume={noop}
            readOnly
          />
          <p className="bench-replay__foot">
            Replayed from the event log MPM recorded during the run, at most {MAX_GAP_MS / 1000}s per pause before the speed-up. No model is called.
            {usage && task.usage.tokensReported !== false && (
              <>
                {" "}
                So far: {formatTokens(usage.input + usage.output)} tokens · {formatCost(usage.cost)}
              </>
            )}
          </p>
        </section>

        <aside className="bench-replay__side">
          {(timeline.task ?? task.task) && <TaskSummary task={(timeline.task ?? task.task)!} />}
          <div className="bench-replay__facts">
            <span>{task.usage.modelCalls} model calls</span>
            <span>{task.usage.toolCalls} tool calls</span>
            <span>
              {task.usage.tokensReported === false
                ? "tokens not reported by the provider"
                : `${formatTokens(task.usage.inputTokens + task.usage.outputTokens)} tokens`}
            </span>
            <span>{formatCost(task.usage.costUsd)}</span>
            <span>{formatDuration(task.durationSeconds)}</span>
            {task.delivery?.prUrl && (
              <a href={task.delivery.prUrl} target="_blank" rel="noreferrer">
                PR #{task.delivery.prNumber} ↗
              </a>
            )}
          </div>
          <div className="tabs ws__tabs">
            <button type="button" className={`tab ${tab === "changes" ? "tab--active" : ""}`} onClick={() => setTab("changes")}>
              Final diff{task.diff ? ` (${task.diff.files.length})` : ""}
            </button>
            <button type="button" className={`tab ${tab === "tests" ? "tab--active" : ""}`} onClick={() => setTab("tests")}>
              Tests ({timeline.tests.length})
            </button>
            <button type="button" className={`tab ${tab === "terminal" ? "tab--active" : ""}`} onClick={() => setTab("terminal")}>
              Terminal ({timeline.terminal.length})
            </button>
          </div>
          <div className="bench-replay__panel">
            {tab === "changes" &&
              (files.length ? (
                <div className="ws-pad">
                  {files.map((file) => (
                    <FileDiffView key={file.path} file={file} />
                  ))}
                </div>
              ) : (
                <p className="auth-hint ws-pad">{task.diff ? "No changes." : "The diff wasn't available when this run was exported."}</p>
              ))}
            {tab === "tests" && <TestsView runs={timeline.tests} />}
            {tab === "terminal" && <TerminalView entries={timeline.terminal} />}
          </div>
          <p className="auth-hint ws-pad">Snapshot exported {formatDate(recordedAt)}. Tests and terminal follow the replay position.</p>
        </aside>
      </div>
    </div>
  );
}
