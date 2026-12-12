/**
 * Benchmark snapshots (schema mpm-benchmark/1): results of real task runs, exported from MPM's database by
 * `python -m app.benchmarks export` and shown at /benchmarks without re-running anything.
 * Types and formatting helpers only; reading the files happens on the server (benchmarks.server.ts).
 */
import type { AgentEvent, DeliveryInfo, GateVerdict, TaskInfo } from "@/lib/agent";

export interface SnapshotDiff {
  text: string;
  truncated: boolean;
  /** collapsed: a regenerated lockfile, counted per file but left out of the text and the totals. */
  files: { path: string; oldPath: string | null; status: string; additions: number; deletions: number; collapsed?: boolean }[];
  additions: number;
  deletions: number;
}

export interface SnapshotEvent extends AgentEvent {
  /** Milliseconds since the session's first event. */
  t: number;
}

export interface SnapshotTask {
  id: string;
  title: string;
  kind: string;
  mode: string;
  status: string;
  statusDetail: string | null;
  branch: string;
  baseCommit: string;
  startedAt: string | null;
  endedAt: string | null;
  /** Active time: gaps over 5 minutes (an errored session resumed later) are capped. */
  durationSeconds: number | null;
  idleSecondsExcluded?: number;
  models: string[];
  usage: {
    inputTokens: number;
    outputTokens: number;
    cacheReadTokens: number;
    cacheWriteTokens: number;
    costUsd: number;
    modelCalls: number;
    toolCalls: number;
    /** False when the model was called but the provider reported no token counts. */
    tokensReported?: boolean;
  };
  task: TaskInfo | null;
  delivery: DeliveryInfo | null;
  diff: SnapshotDiff | null;
  events: SnapshotEvent[];
}

export interface SnapshotSummary {
  tasks: number;
  verdicts: Record<string, number>;
  passed: number;
  passRate: number | null;
  recoveryRounds: number;
  pullRequests: number;
  /** Tasks whose provider reported token counts (older snapshots: absent, meaning all). */
  tokensReportedFor?: number;
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  costUsd: number;
  modelCalls: number;
  toolCalls: number;
  agentSeconds: number;
  startedAt: string | null;
  endedAt: string | null;
}

export interface Snapshot {
  schema: "mpm-benchmark/1";
  id: string;
  name: string;
  description: string | null;
  recordedAt: string;
  mpmCommit: string | null;
  project: { name: string; remoteUrl: string | null; baseBranch: string; testCommand: string | null; setupCommand: string | null };
  models: string[];
  summary: SnapshotSummary;
  tasks: SnapshotTask[];
  digest: string;
}

/** A snapshot as the pages get it: the file, plus whether its digest still matches its content. */
export interface LoadedSnapshot {
  snapshot: Snapshot;
  file: string;
  verified: boolean;
}

/** Same text as the backend's canonical_json: sorted keys, no spaces, JavaScript number formatting. */
export function canonicalJson(value: unknown): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : "null";
  if (typeof value === "boolean" || typeof value === "string") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonicalJson(v)}`).join(",")}}`;
}

export function verdictOf(task: SnapshotTask): GateVerdict | null {
  return task.task?.gate?.verdict ?? null;
}

/** Short task id for tables: "INC-006" from "INC-006: Discount code…", else the source key or issue number. */
export function taskLabel(task: SnapshotTask): { key: string | null; title: string } {
  const match = task.title.match(/^([A-Z][A-Z0-9]+-\d+)\s*[:—-]\s*(.+)$/);
  if (match) return { key: match[1], title: match[2] };
  const source = task.task?.source;
  if (source?.kind === "jira" && source.key) return { key: source.key, title: task.title };
  if (source?.kind === "github_issue" && source.number) return { key: `#${source.number}`, title: task.title };
  return { key: null, title: task.title };
}

export function formatDate(iso: string | null): string {
  if (!iso) return "unknown date";
  return new Date(iso).toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC" }) + " UTC";
}

export function formatDuration(seconds: number | null): string {
  if (seconds == null) return "–";
  if (seconds < 60) return `${seconds.toFixed(0)}s`;
  const m = Math.floor(seconds / 60);
  const s = Math.round(seconds % 60);
  return m < 60 ? `${m}m ${s.toString().padStart(2, "0")}s` : `${Math.floor(m / 60)}h ${(m % 60).toString().padStart(2, "0")}m`;
}

export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n >= 10_000_000 ? 0 : 1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n >= 10_000 ? 0 : 1)}K`;
  return String(n);
}

export function formatCost(usd: number): string {
  if (usd === 0) return "$0";
  return usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`;
}

export function testCounts(run: { passed: number | null; failed: number | null; outcome: string | null } | null | undefined): string {
  if (!run) return "–";
  if (run.passed != null) return `${run.passed}✓ ${run.failed ?? 0}✗`;
  return run.outcome ?? "–";
}
