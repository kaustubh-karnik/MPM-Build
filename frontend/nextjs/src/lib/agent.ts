import { request } from "@/lib/llm";

// ---------------------------------------------------------------- types

export type Mode = "plan" | "review" | "auto" | "full_auto";

export const MODE_INFO: Record<Mode, { label: string; help: string }> = {
  plan: { label: "Plan", help: "Read-only: investigates and proposes a plan" },
  review: { label: "Review", help: "Edits freely; asks before commands" },
  auto: { label: "Auto", help: "Edits and runs commands without asking" },
  full_auto: { label: "Full auto", help: "Auto, and asks less; pushing and pull requests still need your click" },
};

export interface PermissionRule {
  tool: string;
  pattern: string;
  action: "allow" | "deny";
  /** "exact": only this command. Without it, `*` in the pattern is a wildcard. */
  match?: "exact";
}

/** A container that runs next to the sandbox, e.g. a database. Empty fields get the preset's values on save. */
export interface ServiceSetting {
  name?: string;
  image: string;
  port?: number;
  env?: Record<string, string>;
  health?: string | null;
  memory_mb?: number;
}

/** "packages": only package registries and network_hosts. */
export type NetworkMode = "on" | "packages" | "off";

export interface ProjectSettings {
  services?: ServiceSetting[];
  setup_command?: string;
  test_command?: string;
  sandbox_image?: string;
  network?: NetworkMode;
  /** Sites allowed besides the package registries when network is "packages". */
  network_hosts?: string[];
  env?: Record<string, string>;
  permission_rules?: PermissionRule[];
  instructions?: string;
  /** Confirm a pass in a clean environment. Unset: wherever the project's tests can run there. */
  clean_verify?: boolean;
  /** Review finished tasks against the ticket; on unless false. */
  review?: boolean;
  memory_dir?: string;
  memory_suggestions?: boolean;
  /** Model calls per run before it pauses (default 60 in chat, 200 for tasks). */
  max_steps?: number;
  /** Spending limit for queued tasks without their own (default $5; 0 = none). */
  task_budget_usd?: number;
}

export interface Project {
  id: string;
  name: string;
  source: "local" | "git";
  repoPath: string;
  remoteUrl: string | null;
  baseBranch: string;
  defaultMode: Mode;
  settings: ProjectSettings;
  profile: { services?: { root: string; language: string; frameworks?: string[]; test_runner?: string }[]; languages?: string[] };
  detectedTestCommand: string | null;
  sessionCount: number;
  createdAt: string;
  updatedAt: string;
}

export interface BrowseResult {
  root: string;
  path: string;
  absolutePath: string;
  parent: string | null;
  isGitRepo: boolean;
  mounted: boolean;
  entries: { name: string; path: string; isGitRepo: boolean }[];
}

export type SessionStatus =
  | "idle"
  | "queued"
  | "running"
  | "awaiting_approval"
  | "awaiting_input"
  | "error"
  | "cancelled"
  | "interrupted";

export interface Todo {
  content: string;
  status: "pending" | "in_progress" | "done";
}

export interface AgentSession {
  id: string;
  projectId: string;
  title: string;
  kind: string;
  mode: Mode;
  status: SessionStatus;
  statusDetail: string | null;
  modelRef: string | null;
  branch: string;
  baseCommit: string;
  todos: Todo[];
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens?: number;
  cacheWriteTokens?: number;
  costUsd: number;
  budgetUsd: number | null;
  task?: TaskInfo | null;
  delivery?: DeliveryInfo | null;
  createdAt: string;
  updatedAt: string;
}

// ---------------------------------------------------------------- tasks and delivery (Phase 3)

export interface TaskSource {
  kind: "manual" | "github_issue" | "jira";
  title?: string;
  url?: string;
  number?: number;
  key?: string;
  repo?: string;
}

export interface TestRunSummary {
  command: string | null;
  outcome: string | null;
  passed: number | null;
  failed: number | null;
  errors: number | null;
  skipped: number | null;
  failingTests: string[] | null;
  durationMs: number | null;
}

export type GateVerdict = "passed" | "failed" | "infra" | "unverified" | "no_changes";

export interface GateInfo {
  verdict: GateVerdict;
  reason: string | null;
  fixed: string[] | null;
  newFailures: string[] | null;
  warnings: string[] | null;
  after: TestRunSummary | null;
  /** The same tests in a fresh checkout with its own sandbox. Missing on tasks from before this check existed. */
  clean?: { status: "passed" | "failed" | "skipped" | "unavailable"; reason: string; after: TestRunSummary | null } | null;
  /** Whether a test fails on the original code and passes with the change. */
  proof?: { level: ProofLevel; reason: string; tests: string[] } | null;
  /** Lines a person should look at: certificate checks off, secrets, CI changes… */
  risks?: RiskyChange[] | null;
  review?: TaskReview | null;
}

export interface RiskyChange {
  kind: string;
  path: string;
  line: number | null;
  message: string;
}

export interface TaskReview {
  status: "done" | "unavailable";
  model?: string | null;
  reason?: string;
  requirements: { requirement: string; status: "met" | "not_met" | "unclear"; reason: string }[];
  findings: { severity: "high" | "medium" | "low"; file: string; line: number | null; reason: string }[];
  dropped: number;
  /** The agent got the findings and left the code as it is. */
  declined?: boolean;
}

export type ProofLevel = "proven" | "weak" | "unproven" | "unknown" | "not_applicable";

export interface TaskInfo {
  source: TaskSource | null;
  state: "baseline" | "working" | "done";
  rounds: number;
  baseline: TestRunSummary | null;
  gate: GateInfo | null;
  hasEvidence?: boolean;
}

export const PROOF_LABEL: Record<ProofLevel, { label: string; tone: "yes" | "unknown" } | null> = {
  proven: { label: "Fix proven by a test", tone: "yes" },
  weak: { label: "Weak proof", tone: "unknown" },
  unproven: { label: "Fix not proven", tone: "unknown" },
  unknown: { label: "Proof not checked", tone: "unknown" },
  not_applicable: null,
};

export const GATE_LABEL: Record<GateVerdict, { label: string; tone: "yes" | "no" | "unknown" }> = {
  passed: { label: "Verified", tone: "yes" },
  failed: { label: "Tests failing", tone: "no" },
  infra: { label: "Couldn't verify", tone: "unknown" },
  unverified: { label: "Not verified", tone: "unknown" },
  no_changes: { label: "No changes", tone: "unknown" },
};

export interface DeliveryInfo {
  repo: string | null;
  branch: string | null;
  base: string | null;
  prNumber: number | null;
  prUrl: string | null;
  prState: string | null;
  draft: boolean | null;
  pushedCommit: string | null;
  pushedAt: string | null;
}

export interface PublishPreview {
  repo: string | null;
  base: string;
  branch: string;
  existingPr: { number: number; url: string } | null;
  title: string;
  body: string;
  commitMessage: string;
  uncommitted: boolean;
  files: { path: string; status: string; additions: number; deletions: number }[];
  problems: string[];
  warnings: string[];
}

export interface PublishResult extends DeliveryInfo {
  created: boolean;
  warnings: string[];
}

export interface ReviewComment {
  id: string;
  kind: "inline" | "comment" | "review";
  author: string | null;
  body: string;
  path?: string | null;
  line?: number | null;
  state?: string | null;
  url: string | null;
  createdAt: string | null;
  handled: boolean;
}

export interface PullRequestFeedback {
  number: number;
  url: string;
  state: string;
  draft: boolean;
  comments: ReviewComment[];
}

export interface QueueItem {
  id: string;
  projectId: string;
  title: string;
  source: TaskSource;
  status: "queued" | "started" | "failed" | "cancelled";
  sessionId: string | null;
  error: string | null;
  mode: Mode | null;
  createdAt: string | null;
  startedAt: string | null;
}

export interface NewTaskSource {
  kind: "manual" | "github_issue" | "jira";
  text?: string;
  number?: number;
  key?: string;
}

export interface GitHubIssue {
  number: number;
  title: string;
  url: string;
  state: string;
  labels: string[];
  author: string | null;
  comments: number;
  updatedAt: string | null;
}

export interface JiraIssue {
  key: string;
  title: string;
  status: string | null;
  type: string | null;
  priority: string | null;
  labels: string[];
  url: string;
}

export interface Integrations {
  github: { connected: boolean; login?: string | null; apiUrl?: string; host?: string; scopes?: string[]; tokenHint?: string | null };
  jira: { connected: boolean; url?: string; email?: string | null; account?: string | null; defaultJql?: string | null; tokenHint?: string | null };
}

export interface DiffHunk {
  header: string;
  lines: string[];
}

export interface DiffFile {
  path: string;
  oldPath: string | null;
  status: "added" | "deleted" | "modified" | "renamed" | "binary";
  additions: number;
  deletions: number;
  truncated: boolean;
  hunks: DiffHunk[];
}

export interface DiffResult {
  baseCommit: string;
  files: DiffFile[];
  additions: number;
  deletions: number;
}

export interface FileContent {
  path: string;
  binary: boolean;
  deleted?: boolean;
  content: string | null;
  truncated?: boolean;
  size?: number;
}

export interface CheckpointInfo {
  id: string;
  number: number;
  label: string;
  filesChanged: number;
  createdAt: string;
}

export type MemorySection = "conventions" | "commands" | "gotchas" | "decisions";

export const MEMORY_SECTIONS: Record<MemorySection, string> = {
  conventions: "Conventions",
  commands: "Commands & setup",
  gotchas: "Gotchas",
  decisions: "Decisions",
};

export interface MemorySuggestion {
  id: string;
  sessionId: string;
  section: MemorySection;
  title: string;
  body: string;
  why: string | null;
  source: "agent" | "reflection" | string;
  untrusted: boolean;
  status: "pending" | "accepted" | "rejected";
  createdAt: string | null;
}

export interface ProjectMemory {
  path: string;
  content: string | null;
  pending: MemorySuggestion[];
}

export interface AgentEvent {
  id: number;
  type: string;
  data: Record<string, unknown>;
}

// ---------------------------------------------------------------- API

const json = (body: unknown) => JSON.stringify(body);

export const agentApi = {
  environment: () => request<{ sandbox: "docker" | "local" | "refused"; isolated: boolean; problem: string | null; hasProjects: boolean }>("/api/agent/environment"),
  browse: (path?: string) => request<BrowseResult>(`/api/projects/browse${path ? `?path=${encodeURIComponent(path)}` : ""}`),
  projects: () => request<Project[]>("/api/projects"),
  project: (id: string) => request<Project>(`/api/projects/${id}`),
  createProject: (body: { source: "local" | "git"; path?: string; url?: string; branch?: string; name?: string; initGit?: boolean }) =>
    request<Project>("/api/projects", { method: "POST", body: json(body) }),
  updateProject: (id: string, body: Partial<{ name: string; baseBranch: string; defaultMode: Mode; settings: ProjectSettings }>) =>
    request<Project>(`/api/projects/${id}`, { method: "PATCH", body: json(body) }),
  refreshProject: (id: string) => request<Project>(`/api/projects/${id}/refresh`, { method: "POST" }),
  branches: (id: string) => request<{ branches: string[]; current: string }>(`/api/projects/${id}/branches`),
  deleteProject: (id: string) => request<void>(`/api/projects/${id}`, { method: "DELETE" }),

  sessions: (projectId: string) => request<AgentSession[]>(`/api/projects/${projectId}/sessions`),
  createSession: (projectId: string, body: { message?: string; title?: string; mode?: Mode; modelRef?: string }) =>
    request<AgentSession>(`/api/projects/${projectId}/sessions`, { method: "POST", body: json(body) }),
  session: (id: string) => request<AgentSession>(`/api/sessions/${id}`),
  updateSession: (id: string, body: Partial<{ title: string; mode: Mode; modelRef: string; budgetUsd: number; clearBudget: boolean }>) =>
    request<AgentSession>(`/api/sessions/${id}`, { method: "PATCH", body: json(body) }),
  deleteSession: (id: string, deleteBranch?: boolean) =>
    request<void>(`/api/sessions/${id}${deleteBranch === undefined ? "" : `?deleteBranch=${deleteBranch}`}`, { method: "DELETE" }),
  sendMessage: (id: string, content: string) =>
    request<AgentSession>(`/api/sessions/${id}/messages`, { method: "POST", body: json({ content }) }),
  decide: (id: string, approvalId: string, decision: "approve" | "deny", always = false, note?: string) =>
    request<AgentSession>(`/api/sessions/${id}/approvals/${approvalId}`, {
      method: "POST",
      body: json({ decision, always, note }),
    }),
  cancel: (id: string) => request<AgentSession>(`/api/sessions/${id}/cancel`, { method: "POST" }),
  resume: (id: string) => request<AgentSession>(`/api/sessions/${id}/resume`, { method: "POST" }),
  diff: (id: string) => request<DiffResult>(`/api/sessions/${id}/diff`),
  revert: (id: string, path: string, hunkIndex?: number) =>
    request<{ ok: boolean }>(`/api/sessions/${id}/diff/revert`, { method: "POST", body: json({ path, hunkIndex }) }),
  files: (id: string) => request<{ files: string[]; truncated: boolean; changed: Record<string, string> }>(`/api/sessions/${id}/files`),
  file: (id: string, path: string) => request<FileContent>(`/api/sessions/${id}/file?path=${encodeURIComponent(path)}`),
  checkpoints: (id: string) => request<CheckpointInfo[]>(`/api/sessions/${id}/checkpoints`),
  rewind: (id: string, checkpointId: string, code: boolean, conversation: boolean) =>
    request<AgentSession>(`/api/sessions/${id}/rewind`, { method: "POST", body: json({ checkpointId, code, conversation }) }),

  memory: (id: string) => request<{ path: string; suggestions: MemorySuggestion[] }>(`/api/sessions/${id}/memory`),
  decideMemory: (
    id: string,
    suggestionId: string,
    body: { decision: "accept" | "reject"; section?: MemorySection; title?: string; body?: string },
  ) => request<{ suggestion: MemorySuggestion; paths: string[] }>(`/api/sessions/${id}/memory/${suggestionId}`, { method: "POST", body: json(body) }),
  projectMemory: (projectId: string) => request<ProjectMemory>(`/api/projects/${projectId}/memory`),

  // Delivery: publishing is always an explicit click.
  evidenceUrl: (id: string) => `/api/sessions/${id}/evidence`,
  publishPreview: (id: string) => request<PublishPreview>(`/api/sessions/${id}/publish`),
  publish: (id: string, body: { title: string; body: string; commitMessage: string; draft: boolean }) =>
    request<PublishResult>(`/api/sessions/${id}/publish`, { method: "POST", body: json(body) }),
  pullRequest: (id: string) => request<PullRequestFeedback>(`/api/sessions/${id}/pr`),
  addressComments: (id: string, commentIds: string[]) =>
    request<{ ok: boolean }>(`/api/sessions/${id}/pr/address`, { method: "POST", body: json({ commentIds }) }),

  // Tasks
  tasks: (projectId: string) => request<QueueItem[]>(`/api/projects/${projectId}/tasks`),
  createTasks: (
    projectId: string,
    body: { sources: NewTaskSource[]; instructions?: string; mode?: Mode; modelRef?: string; budgetUsd?: number },
  ) => request<QueueItem[]>(`/api/projects/${projectId}/tasks`, { method: "POST", body: json(body) }),
  cancelTask: (itemId: string) => request<QueueItem>(`/api/tasks/${itemId}`, { method: "DELETE" }),
  githubIssues: (projectId: string, labels?: string) =>
    request<GitHubIssue[]>(`/api/projects/${projectId}/github/issues${labels ? `?labels=${encodeURIComponent(labels)}` : ""}`),
  jiraSearch: (q: string) => request<JiraIssue[]>(`/api/integrations/jira/search?q=${encodeURIComponent(q)}`),

  // Integrations
  integrations: () => request<Integrations>("/api/integrations"),
  connectGitHub: (body: { token?: string; apiUrl?: string }) =>
    request<Integrations["github"]>("/api/integrations/github", { method: "PUT", body: json(body) }),
  disconnectGitHub: () => request<void>("/api/integrations/github", { method: "DELETE" }),
  testGitHub: () => request<{ ok: boolean; login?: string; scopes?: string[]; message?: string }>("/api/integrations/github/test", { method: "POST" }),
  connectJira: (body: { url: string; email?: string; token?: string; defaultJql?: string }) =>
    request<Integrations["jira"]>("/api/integrations/jira", { method: "PUT", body: json(body) }),
  disconnectJira: () => request<void>("/api/integrations/jira", { method: "DELETE" }),
};

/** Live event stream. EventSource reconnects by itself and resumes from the last event id. */
export function subscribeEvents(sessionId: string, after: number, onEvent: (event: AgentEvent) => void): () => void {
  const source = new EventSource(`/api/sessions/${sessionId}/events?after=${after}`);
  const handler = (message: MessageEvent) => {
    try {
      onEvent({ id: Number(message.lastEventId), type: message.type, data: JSON.parse(message.data) });
    } catch {
      // ignore malformed frames
    }
  };
  for (const type of EVENT_TYPES) {
    source.addEventListener(type, handler as EventListener);
  }
  return () => source.close();
}

const EVENT_TYPES = [
  "session.created", "user.message", "status", "assistant.delta", "reasoning.delta", "assistant.message", "usage",
  "tool.start", "tool.output", "tool.result", "test.result", "approval.request", "approval.decided", "question",
  "todo", "files.changed", "checkpoint", "checkpoint.saved", "compaction", "fallback", "error", "notice", "mode",
  "diff.reverted", "rewound", "memory.suggested", "memory.decided", "subagent.start", "subagent.tool.start",
  "subagent.tool.result", "subagent.end", "task", "delivery",
];

// ---------------------------------------------------------------- timeline reducer

export interface SubagentStep {
  callId: string;
  name: string;
  args: Record<string, unknown>;
  state: "running" | "done" | "failed";
  summary?: string;
}

export interface ToolItem {
  kind: "tool";
  key: string;
  callId: string;
  name: string;
  args: Record<string, unknown>;
  output: string;
  state: "running" | "done" | "failed";
  summary?: string;
  content?: string;
  data?: Record<string, unknown>;
  /** Steps of a subagent this call started (explore). */
  steps?: SubagentStep[];
}

export type TimelineItem =
  | { kind: "user"; key: string; content: string; answer?: boolean }
  | { kind: "assistant"; key: string; text: string; reasoning: string; streaming: boolean; model?: string }
  | ToolItem
  | {
      kind: "approval";
      key: string;
      approvalId: string;
      callId: string;
      name: string;
      args: Record<string, unknown>;
      reason: string;
      decision?: string;
    }
  | { kind: "question"; key: string; callId: string; question: string; options: string[]; answered: boolean }
  | { kind: "notice"; key: string; text: string; tone: "info" | "warn" | "error" }
  | { kind: "memory"; key: string; suggestion: MemorySuggestion }
  | { kind: "checkpoint"; key: string; number: number; label: string; files: string[] };

export interface TestRun {
  key: string;
  command: string;
  outcome: string;
  passed: number | null;
  failed: number | null;
  errors: number | null;
  skipped: number | null;
  failingTests: string[];
  durationMs: number;
}

export interface TimelineState {
  items: TimelineItem[];
  status: SessionStatus | null;
  statusDetail: string | null;
  todos: Todo[];
  tests: TestRun[];
  terminal: ToolItem[];
  usage: {
    input: number;
    output: number;
    cost: number;
    context: number;
    window: number;
    /** Prompt tokens served from the provider's cache, in total and for the latest call. */
    cacheRead: number;
    lastInput: number;
    lastCacheRead: number;
  } | null;
  lastEventId: number;
  filesVersion: number;
  needsReload: boolean;
  /** Task-mode progress and the latest delivery, as they change (the session record has them too). */
  task: TaskInfo | null;
  delivery: DeliveryInfo | null;
}

export const emptyTimeline = (): TimelineState => ({
  items: [],
  status: null,
  statusDetail: null,
  todos: [],
  tests: [],
  terminal: [],
  usage: null,
  lastEventId: 0,
  filesVersion: 0,
  needsReload: false,
  task: null,
  delivery: null,
});

const TERMINAL_TOOLS = new Set(["run_command", "run_tests", "setup", "verify"]);

function str(value: unknown): string {
  return typeof value === "string" ? value : value == null ? "" : String(value);
}

export function applyEvents(state: TimelineState, events: AgentEvent[]): TimelineState {
  if (!events.length) return state;
  const next: TimelineState = { ...state, items: [...state.items], terminal: [...state.terminal], tests: [...state.tests] };
  for (const event of events) {
    if (event.id && event.id <= next.lastEventId) continue;
    apply(next, event);
    if (event.id) next.lastEventId = event.id;
  }
  return next;
}

function updateTool(state: TimelineState, callId: string, fn: (item: ToolItem) => ToolItem) {
  const index = state.items.findIndex((i) => i.kind === "tool" && i.callId === callId);
  if (index >= 0) state.items[index] = fn(state.items[index] as ToolItem);
  const t = state.terminal.findIndex((i) => i.callId === callId);
  if (t >= 0) state.terminal[t] = fn(state.terminal[t]);
}

function lastStreamingAssistant(state: TimelineState) {
  const last = state.items[state.items.length - 1];
  return last && last.kind === "assistant" && last.streaming ? state.items.length - 1 : -1;
}

function apply(state: TimelineState, event: AgentEvent) {
  const d = event.data;
  const key = `e${event.id}`;
  switch (event.type) {
    case "user.message":
      state.items.push({ kind: "user", key, content: str(d.content), answer: Boolean(d.answers) });
      if (d.answers) {
        state.items = state.items.map((i) => (i.kind === "question" && i.callId === d.answers ? { ...i, answered: true } : i));
      }
      break;
    case "status":
      state.status = str(d.status) as SessionStatus;
      state.statusDetail = d.detail ? str(d.detail) : null;
      if (state.status !== "running" && state.status !== "queued") {
        const i = lastStreamingAssistant(state);
        if (i >= 0) state.items[i] = { ...(state.items[i] as Extract<TimelineItem, { kind: "assistant" }>), streaming: false };
      }
      if (state.status === "cancelled") {
        state.items.push({ kind: "notice", key, text: state.statusDetail ?? "Stopped.", tone: "warn" });
      } else if (state.status === "interrupted") {
        state.items.push({ kind: "notice", key, text: state.statusDetail ?? "Interrupted.", tone: "warn" });
      } else if (state.status === "idle" && state.statusDetail) {
        state.items.push({ kind: "notice", key, text: state.statusDetail, tone: "info" });
      }
      break;
    case "assistant.delta":
    case "reasoning.delta": {
      let i = lastStreamingAssistant(state);
      if (i < 0) {
        state.items.push({ kind: "assistant", key, text: "", reasoning: "", streaming: true });
        i = state.items.length - 1;
      }
      const item = state.items[i] as Extract<TimelineItem, { kind: "assistant" }>;
      state.items[i] =
        event.type === "assistant.delta"
          ? { ...item, text: item.text + str(d.text) }
          : { ...item, reasoning: item.reasoning + str(d.text) };
      break;
    }
    case "assistant.message": {
      const i = lastStreamingAssistant(state);
      const content = str(d.content);
      const reasoning = str(d.reasoning);
      if (i >= 0) {
        const item = state.items[i] as Extract<TimelineItem, { kind: "assistant" }>;
        state.items[i] = { ...item, text: content, reasoning: item.reasoning || reasoning, streaming: false, model: str(d.model) };
        if (!content && !state.items[i].reasoning) state.items.splice(i, 1);
      } else if (content || reasoning) {
        state.items.push({ kind: "assistant", key, text: content, reasoning, streaming: false, model: str(d.model) });
      }
      break;
    }
    case "tool.start": {
      const item: ToolItem = {
        kind: "tool",
        key,
        callId: str(d.callId),
        name: str(d.name),
        args: (d.arguments as Record<string, unknown>) ?? {},
        output: "",
        state: "running",
      };
      const existing = state.items.findIndex((x) => x.kind === "tool" && x.callId === item.callId);
      if (existing >= 0) state.items[existing] = item;
      else state.items.push(item);
      if (TERMINAL_TOOLS.has(item.name)) state.terminal.push(item);
      break;
    }
    case "tool.output":
      updateTool(state, str(d.callId), (item) => ({ ...item, output: (item.output + str(d.text)).slice(-200_000) }));
      break;
    case "tool.result": {
      const callId = str(d.callId);
      const has = state.items.some((x) => x.kind === "tool" && x.callId === callId);
      if (!has) {
        // Results without a start: refused calls (not allowed, declined, unknown tool).
        state.items.push({ kind: "tool", key, callId, name: str(d.name), args: {}, output: "", state: "running" });
      }
      updateTool(state, callId, (item) => ({
        ...item,
        state: d.ok ? "done" : "failed",
        summary: str(d.summary),
        content: str(d.content),
        data: (d.data as Record<string, unknown>) ?? {},
      }));
      break;
    }
    case "test.result":
      state.tests.push({
        key,
        command: str(d.command),
        outcome: str(d.outcome),
        passed: (d.passed as number | null) ?? null,
        failed: (d.failed as number | null) ?? null,
        errors: (d.errors as number | null) ?? null,
        skipped: (d.skipped as number | null) ?? null,
        failingTests: (d.failingTests as string[]) ?? [],
        durationMs: Number(d.durationMs ?? 0),
      });
      break;
    case "approval.request":
      state.items.push({
        kind: "approval",
        key,
        approvalId: str(d.approvalId),
        callId: str(d.callId),
        name: str(d.name),
        args: (d.arguments as Record<string, unknown>) ?? {},
        reason: str(d.reason),
      });
      break;
    case "approval.decided":
      state.items = state.items.map((i) =>
        i.kind === "approval" && i.approvalId === d.approvalId ? { ...i, decision: str(d.decision) } : i,
      );
      break;
    case "question":
      state.items.push({
        kind: "question",
        key,
        callId: str(d.callId),
        question: str(d.question),
        options: (d.options as string[]) ?? [],
        answered: false,
      });
      break;
    case "todo":
      state.todos = (d.items as Todo[]) ?? [];
      break;
    case "files.changed":
    case "diff.reverted":
    case "checkpoint.saved":
      state.filesVersion += 1;
      break;
    case "checkpoint":
      state.items.push({ kind: "checkpoint", key, number: Number(d.number), label: str(d.label), files: (d.files as string[]) ?? [] });
      state.filesVersion += 1;
      break;
    case "usage":
      state.usage = {
        input: Number(d.totalInputTokens ?? 0),
        output: Number(d.totalOutputTokens ?? 0),
        cost: Number(d.totalCostUsd ?? 0),
        context: Number(d.contextTokens ?? 0),
        window: Number(d.contextWindow ?? 0),
        cacheRead: Number(d.totalCacheReadTokens ?? 0),
        lastInput: Number(d.inputTokens ?? 0),
        lastCacheRead: Number(d.cacheReadTokens ?? 0),
      };
      break;
    case "compaction":
      state.items.push({ kind: "notice", key, text: describeCompaction(d), tone: "info" });
      break;
    case "memory.suggested":
      for (const suggestion of (d.suggestions as MemorySuggestion[]) ?? []) {
        if (!state.items.some((i) => i.kind === "memory" && i.suggestion.id === suggestion.id)) {
          state.items.push({ kind: "memory", key: `${key}-${suggestion.id}`, suggestion });
        }
      }
      break;
    case "memory.decided": {
      const decided = d.suggestion as MemorySuggestion | undefined;
      if (decided) {
        state.items = state.items.map((i) => (i.kind === "memory" && i.suggestion.id === decided.id ? { ...i, suggestion: decided } : i));
      }
      break;
    }
    case "subagent.tool.start": {
      const step: SubagentStep = {
        callId: str(d.callId),
        name: str(d.name),
        args: (d.arguments as Record<string, unknown>) ?? {},
        state: "running",
      };
      updateTool(state, str(d.parentCallId), (item) => ({ ...item, steps: [...(item.steps ?? []), step] }));
      break;
    }
    case "subagent.tool.result":
      updateTool(state, str(d.parentCallId), (item) => ({
        ...item,
        steps: (item.steps ?? []).map((s) =>
          s.callId === d.callId ? { ...s, state: d.ok ? "done" : "failed", summary: str(d.summary) } : s,
        ),
      }));
      break;
    case "fallback":
      state.items.push({ kind: "notice", key, text: `Switched to ${str(d.to)} (${str(d.reason)}).`, tone: "warn" });
      break;
    case "error":
      state.items.push({ kind: "notice", key, text: str(d.message), tone: "error" });
      break;
    case "notice":
      state.items.push({ kind: "notice", key, text: str(d.text), tone: "info" });
      break;
    case "task":
      state.task = (d.task as TaskInfo | null) ?? null;
      break;
    case "delivery": {
      state.delivery = d as unknown as DeliveryInfo;
      const verb = d.created ? "Opened" : "Pushed an update to";
      state.items.push({ kind: "notice", key, text: `${verb} pull request #${str(d.prNumber)}: ${str(d.prUrl)}`, tone: "info" });
      for (const warning of (d.warnings as string[] | undefined) ?? []) state.items.push({ kind: "notice", key: `${key}-w${warning.length}`, text: warning, tone: "warn" });
      break;
    }
      break;
    case "mode":
      state.items.push({ kind: "notice", key, text: `Mode set to ${MODE_INFO[str(d.mode) as Mode]?.label ?? str(d.mode)}.`, tone: "info" });
      break;
    case "rewound":
      if (d.conversation) state.needsReload = true;
      else {
        state.items.push({ kind: "notice", key, text: `Code rewound to checkpoint ${d.checkpoint}.`, tone: "info" });
        state.filesVersion += 1;
      }
      break;
    default:
      break;
  }
}

function describeCompaction(d: Record<string, unknown>): string {
  const before = Number(d.tokensBefore ?? 0);
  const after = Number(d.tokensAfter ?? 0);
  const saved = before && after && before > after ? ` (~${Math.round((before - after) / 1000)}k tokens freed)` : "";
  if (Number(d.tier) === 1) {
    return `Cleared ${d.messages} old tool outputs from the model's context${saved}. They are saved and the agent can read them again.`;
  }
  const why = d.reason ? ` because ${str(d.reason)}` : "";
  return `Summarised ${d.messages} earlier messages to stay within the model's context window${why}${saved}.`;
}

/** Share of prompt tokens served from the provider's cache (cheaper and faster), or null before any usage. */
export function cacheHitRate(usage: TimelineState["usage"]): number | null {
  if (!usage || !usage.input) return null;
  return Math.min(1, usage.cacheRead / usage.input);
}

export function describeTool(item: { name: string; args: Record<string, unknown> }): string {
  const a = item.args;
  const path = typeof a.path === "string" ? a.path : "";
  switch (item.name) {
    case "read_file":
      return `Read ${path}${a.start_line ? `:${a.start_line}${a.end_line ? `-${a.end_line}` : ""}` : ""}`;
    case "edit_file":
    case "multi_edit":
      return `Edit ${path}`;
    case "write_file":
      return `Write ${path}`;
    case "delete_file":
      return `Delete ${path}`;
    case "list_dir":
      return `List ${path || "."}`;
    case "glob":
      return `Find ${str(a.pattern)}`;
    case "grep":
      return `Search "${str(a.pattern)}"${path ? ` in ${path}` : ""}`;
    case "run_command":
      return `$ ${str(a.command)}`;
    case "run_tests":
      return `Run tests${a.target ? ` ${str(a.target)}` : ""}${a.command ? `: ${str(a.command)}` : ""}`;
    case "setup":
      return `Prepare environment: ${str(a.command)}`;
    case "review":
      return "Review the change against the ticket";
    case "find_relevant_files":
      return `Find files for "${str(a.query).slice(0, 80)}"`;
    case "git_status":
      return "git status";
    case "git_diff":
      return `git diff${path ? ` ${path}` : ""}`;
    case "git_log":
      return `git log${path ? ` ${path}` : ""}`;
    case "git_commit":
      return `Commit: ${str(a.message).split("\n")[0]}`;
    case "todo_write":
      return "Update plan";
    case "repo_map":
      return Array.isArray(a.focus) && a.focus.length ? `Map code around ${(a.focus as string[]).slice(0, 3).join(", ")}` : "Map the code";
    case "explore":
      return `Explore: ${str(a.task).slice(0, 100)}`;
    case "read_output":
      return `Read saved output${a.offset ? ` from line ${str(a.offset)}` : ""}`;
    case "notes":
      return a.action === "read" ? "Read notes" : "Update notes";
    case "remember":
      return `Suggest memory: ${str(a.title)}`;
    case "ask_user":
      return "Question for you";
    default:
      return item.name;
  }
}

export const STATUS_LABEL: Record<SessionStatus, string> = {
  idle: "Idle",
  queued: "Starting…",
  running: "Working…",
  awaiting_approval: "Needs approval",
  awaiting_input: "Waiting for your answer",
  error: "Error",
  cancelled: "Stopped",
  interrupted: "Interrupted",
};
