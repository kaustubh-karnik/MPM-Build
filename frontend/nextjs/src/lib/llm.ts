/** Send the browser to the login page (keeping where it was), unless it's already on login or setup. */
export function redirectToLogin(): void {
  const { pathname, search } = window.location;
  if (pathname.startsWith("/login") || pathname.startsWith("/setup")) {
    return;
  }
  // A full page load on purpose: it drops everything the signed-out page still holds in memory.
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.href = `/login?next=${encodeURIComponent(pathname + search)}`;
}

export interface Preset {
  id: string;
  label: string;
  kind: "openai" | "azure" | "anthropic";
  base_url: string;
  needs_api_key: boolean;
  local: boolean;
  can_list_models: boolean;
  key_hint: string;
  docs_url: string;
  notes: string;
  base_url_editable: boolean;
}

export interface LlmModel {
  id: string;
  providerId: string;
  modelId: string;
  displayName: string | null;
  source: "discovered" | "manual";
  enabled: boolean;
  contextWindow: number | null;
  maxOutputTokens: number | null;
  supportsTools: boolean | null;
  supportsStreaming: boolean | null;
  /** none | minimal | low | medium | high; null = the provider's default. */
  reasoningEffort: string | null;
  /** Send the model's reasoning back on later calls. null = auto (on, except OpenAI, Azure and Anthropic). */
  carryReasoning: boolean | null;
  inputPricePerMtok: number | null;
  outputPricePerMtok: number | null;
  lastProbeAt: string | null;
  lastProbeError: string | null;
}

export interface Provider {
  id: string;
  name: string;
  preset: string;
  presetLabel: string;
  kind: string;
  baseUrl: string;
  enabled: boolean;
  hasApiKey: boolean;
  apiKeyHint: string | null;
  settings: Record<string, unknown>;
  lastTestAt: string | null;
  lastTestOk: boolean | null;
  lastTestError: string | null;
  modelCount: number;
  models: LlmModel[];
}

export interface TestStep {
  name: string;
  ok: boolean | null;
  detail: string;
  ms: number;
}

export interface TestResult {
  ok: boolean;
  steps: TestStep[];
  modelsAdded?: number;
  model?: LlmModel;
}

export interface RoleEntry {
  modelRef: string;
  modelId: string;
  providerId: string;
  providerName: string;
  usable: boolean;
  supportsTools: boolean | null;
}

export interface RolesResponse {
  roles: string[];
  assignments: Record<string, RoleEntry[]>;
}

export interface UsageRow {
  provider: string;
  model: string;
  calls: number;
  successfulCalls: number;
  inputTokens: number;
  outputTokens: number;
  costUsd: number | null;
}

export class LlmApiError extends Error {}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    cache: "no-store",
  });
  if (response.status === 401) {
    redirectToLogin();
  }
  if (!response.ok) {
    let message = `Request failed (HTTP ${response.status})`;
    try {
      const body = await response.json();
      const detail = body?.detail;
      if (typeof detail?.message === "string") message = detail.message;
      else if (Array.isArray(detail) && detail[0]?.msg) message = String(detail[0].msg);
    } catch {
      // keep the generic message
    }
    throw new LlmApiError(message);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

const json = (body: unknown) => JSON.stringify(body);

export const llmApi = {
  presets: () => request<Preset[]>("/api/llm/presets"),
  providers: () => request<Provider[]>("/api/llm/providers"),
  createProvider: (body: { preset: string; name?: string; baseUrl?: string; apiKey?: string }) =>
    request<Provider>("/api/llm/providers", { method: "POST", body: json(body) }),
  updateProvider: (id: string, body: Partial<{ name: string; baseUrl: string; apiKey: string; enabled: boolean }>) =>
    request<Provider>(`/api/llm/providers/${id}`, { method: "PATCH", body: json(body) }),
  deleteProvider: (id: string) => request<void>(`/api/llm/providers/${id}`, { method: "DELETE" }),
  testProvider: (id: string) => request<TestResult>(`/api/llm/providers/${id}/test`, { method: "POST" }),
  models: (providerId: string) => request<LlmModel[]>(`/api/llm/providers/${providerId}/models`),
  addModel: (providerId: string, modelId: string) =>
    request<LlmModel>(`/api/llm/providers/${providerId}/models`, { method: "POST", body: json({ modelId }) }),
  setModelsEnabled: (providerId: string, modelIds: string[], enabled: boolean) =>
    request<LlmModel[]>(`/api/llm/providers/${providerId}/models/enable`, {
      method: "POST",
      body: json({ modelIds, enabled }),
    }),
  updateModel: (id: string, body: Partial<Omit<LlmModel, "id" | "providerId" | "modelId" | "source">>) =>
    request<LlmModel>(`/api/llm/models/${id}`, { method: "PATCH", body: json(body) }),
  deleteModel: (id: string) => request<void>(`/api/llm/models/${id}`, { method: "DELETE" }),
  probeModel: (id: string) => request<TestResult>(`/api/llm/models/${id}/probe`, { method: "POST" }),
  roles: () => request<RolesResponse>("/api/llm/roles"),
  setRole: (role: string, modelIds: string[]) =>
    request<RolesResponse>(`/api/llm/roles/${role}`, { method: "PUT", body: json({ modelIds }) }),
  usage: (days = 30) => request<{ days: number; models: UsageRow[] }>(`/api/llm/usage?days=${days}`),
};

export interface PlaygroundDone {
  model: string;
  provider: string;
  latencyMs: number;
  inputTokens: number | null;
  outputTokens: number | null;
  costUsd: number | null;
}

export interface PlaygroundHandlers {
  onText: (text: string) => void;
  onReasoning?: (text: string) => void;
  onFallback?: (next: string, reason: string) => void;
  onDone: (done: PlaygroundDone) => void;
  onError: (message: string) => void;
}

/** Streams a playground reply (server-sent events over a POST). */
export async function runPlayground(
  body: { prompt: string; role?: string; modelId?: string },
  handlers: PlaygroundHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch("/api/llm/playground", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (response.status === 401) redirectToLogin();
  if (!response.ok || !response.body) {
    handlers.onError(`Request failed (HTTP ${response.status})`);
    return;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      boundary = buffer.indexOf("\n\n");
      let event = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (!data) continue;
      const payload = JSON.parse(data);
      if (event === "text") handlers.onText(payload.text);
      else if (event === "reasoning") handlers.onReasoning?.(payload.text);
      else if (event === "fallback") handlers.onFallback?.(payload.next, payload.reason);
      else if (event === "done") handlers.onDone(payload as PlaygroundDone);
      else if (event === "error") handlers.onError(payload.message);
    }
  }
}

export const ROLE_INFO: Record<string, { label: string; description: string }> = {
  main: {
    label: "Main",
    description: "Drives the agent: reading code, editing, running tests. Use your strongest model with tool calling.",
  },
  fast: {
    label: "Fast",
    description: "Cheap jobs: commit messages, titles, summarizing long sessions. Falls back to Main when empty.",
  },
  reviewer: {
    label: "Reviewer",
    description:
      "Checks a finished task against its ticket, without seeing the agent's reasoning. A different model than Main catches more. When empty, it uses the task's own model.",
  },
};

export function formatTokens(value: number | null): string {
  if (!value) return "—";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(value % 1_000_000 ? 1 : 0)}M`;
  if (value >= 1000) return `${Math.round(value / 1000)}K`;
  return String(value);
}
