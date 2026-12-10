"use client";

import { useCallback, useEffect, useState } from "react";

import { Playground } from "@/components/llm/Playground";
import { ProviderCard } from "@/components/llm/ProviderCard";
import { ProviderWizard } from "@/components/llm/ProviderWizard";
import { RolesEditor } from "@/components/llm/RolesEditor";
import { LlmModel, Provider, RolesResponse, llmApi } from "@/lib/llm";

export default function ModelsSettingsPage() {
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [roles, setRoles] = useState<RolesResponse | null>(null);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      const [nextProviders, nextRoles] = await Promise.all([llmApi.providers(), llmApi.roles()]);
      setProviders(nextProviders);
      setRoles(nextRoles);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    reload();
  }, [reload]);

  async function onWizardFinished(_provider: Provider, enabled: LlmModel[]) {
    setAdding(false);
    // First model ever: make it the main model so the app works right away.
    if (enabled.length && roles && (roles.assignments.main ?? []).length === 0) {
      await llmApi.setRole("main", [enabled[0].id]).catch(() => undefined);
    }
    await reload();
  }

  if (!providers || !roles) {
    return <p className="auth-hint">{error ?? "Loading…"}</p>;
  }

  const mainMissing = (roles.assignments.main ?? []).length === 0;

  return (
    <div className="settings-page">
      <header className="settings-page__header">
        <div>
          <h2 className="settings-page__title">Models & providers</h2>
          <p className="auth-hint">
            Connect cloud providers or local models, choose which models MPM may use, and assign them to roles.
          </p>
        </div>
        {!adding && (
          <button type="button" className="auth-button" onClick={() => setAdding(true)}>
            Add provider
          </button>
        )}
      </header>

      {mainMissing && providers.length > 0 && (
        <p className="llm-banner">No model is assigned to the Main role yet. MPM can&apos;t run the agent until one is.</p>
      )}

      {adding && (
        <section className="llm-card">
          <ProviderWizard onFinished={onWizardFinished} onCancel={() => setAdding(false)} />
        </section>
      )}

      {providers.length === 0 && !adding && (
        <section className="llm-empty">
          <p>No providers yet.</p>
          <button type="button" className="auth-button" onClick={() => setAdding(true)}>
            Connect your first LLM
          </button>
        </section>
      )}

      <div className="llm-card-list">
        {providers.map((provider) => (
          <ProviderCard key={provider.id} provider={provider} onChanged={reload} />
        ))}
      </div>

      {providers.length > 0 && (
        <>
          <h2 className="settings-page__subtitle">Roles</h2>
          <RolesEditor providers={providers} roles={roles} onChanged={setRoles} />
          <h2 className="settings-page__subtitle">Playground</h2>
          <p className="auth-hint">Send a prompt through a role (including fallbacks) or to a single model.</p>
          <Playground providers={providers} />
        </>
      )}
      {error && <p className="auth-error">{error}</p>}
    </div>
  );
}
