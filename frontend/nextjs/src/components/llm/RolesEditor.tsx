"use client";

import { useState } from "react";

import { CapabilityBadge } from "@/components/llm/TestSteps";
import { Provider, ROLE_INFO, RolesResponse, llmApi } from "@/lib/llm";

export function RolesEditor({
  providers,
  roles,
  onChanged,
}: {
  providers: Provider[];
  roles: RolesResponse;
  onChanged: (roles: RolesResponse) => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const enabledModels = providers
    .filter((p) => p.enabled)
    .flatMap((p) => p.models.filter((m) => m.enabled).map((m) => ({ ...m, providerName: p.name })));

  async function save(role: string, modelIds: string[]) {
    setBusy(true);
    setError(null);
    try {
      onChanged(await llmApi.setRole(role, modelIds));
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="llm-roles">
      {roles.roles.map((role) => {
        const chain = roles.assignments[role] ?? [];
        const ids = chain.map((entry) => entry.modelRef);
        const available = enabledModels.filter((m) => !ids.includes(m.id));
        const info = ROLE_INFO[role] ?? { label: role, description: "" };
        return (
          <section key={role} className="llm-role">
            <h3 className="llm-role__title">{info.label}</h3>
            <p className="auth-hint">{info.description}</p>
            <ol className="llm-chain">
              {chain.map((entry, index) => (
                <li key={entry.modelRef} className={`llm-chain__item ${entry.usable ? "" : "llm-chain__item--off"}`}>
                  <span className="llm-chain__pos">{index === 0 ? "Primary" : `Fallback ${index}`}</span>
                  <span className="llm-chain__model">
                    {entry.providerName} / {entry.modelId}
                    {!entry.usable && " (disabled, skipped)"}
                  </span>
                  {role === "main" && <CapabilityBadge value={entry.supportsTools} label="tools" />}
                  <span className="llm-chain__buttons">
                    <button
                      type="button"
                      className="llm-icon-button"
                      disabled={busy || index === 0}
                      aria-label="Move up"
                      onClick={() => {
                        const next = [...ids];
                        [next[index - 1], next[index]] = [next[index], next[index - 1]];
                        save(role, next);
                      }}
                    >
                      ↑
                    </button>
                    <button
                      type="button"
                      className="llm-icon-button"
                      disabled={busy || index === chain.length - 1}
                      aria-label="Move down"
                      onClick={() => {
                        const next = [...ids];
                        [next[index + 1], next[index]] = [next[index], next[index + 1]];
                        save(role, next);
                      }}
                    >
                      ↓
                    </button>
                    <button
                      type="button"
                      className="llm-icon-button"
                      disabled={busy}
                      aria-label="Remove"
                      onClick={() => save(role, ids.filter((id) => id !== entry.modelRef))}
                    >
                      ×
                    </button>
                  </span>
                </li>
              ))}
              {chain.length === 0 && (
                <li className="auth-hint">{role === "fast" ? "Not set: uses the Main models." : role === "reviewer" ? "Not set: uses the task's own model." : "No model assigned yet."}</li>
              )}
            </ol>
            {available.length > 0 && chain.length < 5 && (
              <select
                className="auth-input llm-role__add"
                value=""
                disabled={busy}
                onChange={(e) => e.target.value && save(role, [...ids, e.target.value])}
              >
                <option value="">{chain.length ? "Add a fallback model…" : "Choose a model…"}</option>
                {available.map((model) => (
                  <option key={model.id} value={model.id}>
                    {model.providerName} / {model.modelId}
                    {model.supportsTools === false ? " (no tool calling)" : ""}
                  </option>
                ))}
              </select>
            )}
            {enabledModels.length === 0 && <p className="auth-hint">Enable models on a provider first.</p>}
          </section>
        );
      })}
      {error && <p className="auth-error">{error}</p>}
    </div>
  );
}
