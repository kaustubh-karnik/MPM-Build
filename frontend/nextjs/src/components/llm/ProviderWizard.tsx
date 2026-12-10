"use client";

import { FormEvent, useEffect, useMemo, useState } from "react";

import { TestSteps } from "@/components/llm/TestSteps";
import {
  LlmModel,
  Preset,
  Provider,
  TestResult,
  formatTokens,
  llmApi,
} from "@/lib/llm";

type Step = "pick" | "configure" | "models";

const MAX_VISIBLE_MODELS = 200;

/**
 * Add-provider flow: pick a preset → enter URL/key → save and test → choose models to enable.
 * `onFinished` gets the provider and the models that were enabled.
 */
export function ProviderWizard({
  onFinished,
  onCancel,
}: {
  onFinished: (provider: Provider, enabled: LlmModel[]) => void;
  onCancel?: () => void;
}) {
  const [presets, setPresets] = useState<Preset[]>([]);
  const [step, setStep] = useState<Step>("pick");
  const [preset, setPreset] = useState<Preset | null>(null);
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [provider, setProvider] = useState<Provider | null>(null);
  const [test, setTest] = useState<TestResult | null>(null);
  const [models, setModels] = useState<LlmModel[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [filter, setFilter] = useState("");
  const [manualModel, setManualModel] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Set when the post-enable check fails: models enabled, but the first one didn't answer.
  const [unverified, setUnverified] = useState<LlmModel[] | null>(null);

  useEffect(() => {
    llmApi
      .presets()
      .then(setPresets)
      .catch((err: Error) => setError(err.message));
  }, []);

  function choose(next: Preset) {
    setPreset(next);
    setName(next.label);
    setBaseUrl(next.base_url);
    setApiKey("");
    setError(null);
    setStep("configure");
  }

  async function saveAndTest(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!preset) return;
    setBusy(true);
    setError(null);
    try {
      // Re-use the provider if the user goes back and fixes the key or URL.
      const saved = provider
        ? await llmApi.updateProvider(provider.id, {
            name,
            ...(preset.base_url_editable ? { baseUrl } : {}),
            ...(apiKey ? { apiKey } : {}),
          })
        : await llmApi.createProvider({
            preset: preset.id,
            name,
            baseUrl: preset.base_url_editable ? baseUrl : undefined,
            apiKey: apiKey || undefined,
          });
      setProvider(saved);
      const result = await llmApi.testProvider(saved.id);
      setTest(result);
      if (result.ok || !preset.can_list_models) {
        const listed = await llmApi.models(saved.id);
        setModels(listed);
        setSelected(new Set(listed.filter((m) => m.enabled).map((m) => m.id)));
        setStep("models");
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function addManualModel() {
    if (!provider || !manualModel.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const added = await llmApi.addModel(provider.id, manualModel.trim());
      setModels((prev) => [...prev, added]);
      setSelected((prev) => new Set(prev).add(added.id));
      setManualModel("");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function finish() {
    if (!provider) return;
    setBusy(true);
    setError(null);
    try {
      const ids = Array.from(selected);
      const enabled = ids.length
        ? await llmApi.setModelsEnabled(provider.id, ids, true)
        : [];
      if (enabled.length) {
        // Now that a model is enabled, the test also sends it a real prompt. Some servers list
        // models without checking the key, so this is the first point a bad key or model shows up.
        const result = await llmApi.testProvider(provider.id);
        setTest(result);
        if (!result.ok) {
          setUnverified(enabled);
          setError(
            "The first enabled model didn't answer. Fix the key or model, or continue and fix it later in Settings.",
          );
          setBusy(false);
          return;
        }
      }
      onFinished(provider, enabled);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  const visibleModels = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    const matching = needle
      ? models.filter((m) => m.modelId.toLowerCase().includes(needle))
      : models;
    return matching.slice(0, MAX_VISIBLE_MODELS);
  }, [models, filter]);

  if (step === "pick") {
    const groups: [string, Preset[]][] = [
      ["Cloud providers", presets.filter((p) => !p.local && p.id !== "custom")],
      [
        "On your machine or network",
        presets.filter((p) => p.local || p.id === "custom"),
      ],
    ];
    return (
      <div className="llm-wizard">
        {groups.map(([title, items]) => (
          <section key={title}>
            <h3 className="llm-wizard__group">{title}</h3>
            <div className="llm-preset-grid">
              {items.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className="llm-preset"
                  onClick={() => choose(item)}
                >
                  <span className="llm-preset__label">{item.label}</span>
                  <span className="llm-preset__meta">
                    {item.local
                      ? "No key needed"
                      : item.needs_api_key
                        ? "API key"
                        : "Key optional"}
                  </span>
                </button>
              ))}
            </div>
          </section>
        ))}
        {error && <p className="auth-error">{error}</p>}
        {onCancel && (
          <div className="llm-actions">
            <button
              type="button"
              className="llm-button llm-button--ghost"
              onClick={onCancel}
            >
              Cancel
            </button>
          </div>
        )}
      </div>
    );
  }

  if (step === "configure" && preset) {
    return (
      <form className="llm-wizard" onSubmit={saveAndTest}>
        <h3 className="llm-wizard__title">{preset.label}</h3>
        {preset.notes && <p className="auth-hint">{preset.notes}</p>}
        <label className="auth-label">
          Name
          <input
            className="auth-input"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <label className="auth-label">
          Base URL
          <input
            className="auth-input"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            disabled={!preset.base_url_editable}
            placeholder="https://host/v1"
            required
          />
        </label>
        {(preset.needs_api_key || preset.id === "custom" || preset.local) && (
          <label className="auth-label">
            API key {preset.needs_api_key ? "" : "(optional)"}
            <input
              className="auth-input"
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={
                provider?.hasApiKey
                  ? "Saved; leave empty to keep it"
                  : preset.key_hint
              }
              required={preset.needs_api_key && !provider?.hasApiKey}
            />
            {preset.docs_url && (
              <a
                className="llm-link"
                href={preset.docs_url}
                target="_blank"
                rel="noreferrer"
              >
                Where do I get this?
              </a>
            )}
          </label>
        )}
        <p className="auth-hint">
          The key is encrypted before it is stored and is never shown again.
        </p>
        {test && <TestSteps steps={test.steps} />}
        {error && <p className="auth-error">{error}</p>}
        <div className="llm-actions">
          <button
            type="button"
            className="llm-button llm-button--ghost"
            onClick={() => {
              setStep("pick");
              setTest(null);
            }}
            disabled={busy || Boolean(provider)}
          >
            Back
          </button>
          <button className="auth-button" type="submit" disabled={busy}>
            {busy
              ? "Testing…"
              : test && !test.ok
                ? "Save and test again"
                : "Save and test connection"}
          </button>
        </div>
      </form>
    );
  }

  return (
    <div className="llm-wizard">
      <h3 className="llm-wizard__title">Choose models</h3>
      {test && <TestSteps steps={test.steps} />}
      <p className="auth-hint">
        Enable the models you want to use. Prefer models with tool calling for
        the agent; you can probe each one afterwards.
      </p>
      {models.length > 0 && (
        <input
          className="auth-input"
          placeholder={`Search ${models.length} models`}
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
      )}
      <div className="llm-model-picker">
        {visibleModels.map((model) => (
          <label key={model.id} className="llm-model-option">
            <input
              type="checkbox"
              checked={selected.has(model.id)}
              onChange={(e) => {
                const next = new Set(selected);
                if (e.target.checked) next.add(model.id);
                else next.delete(model.id);
                setSelected(next);
              }}
            />
            <span className="llm-model-option__id">{model.modelId}</span>
            <span className="llm-model-option__ctx">
              {formatTokens(model.contextWindow)}
            </span>
          </label>
        ))}
        {models.length === 0 && (
          <p className="auth-hint">No models listed. Add one by name below.</p>
        )}
        {models.length > visibleModels.length && (
          <p className="auth-hint">
            Showing {visibleModels.length} of {models.length}; refine the
            search.
          </p>
        )}
      </div>
      <div className="llm-inline-form">
        <input
          className="auth-input"
          placeholder={
            preset?.kind === "azure"
              ? "Deployment name"
              : "Add a model by exact name"
          }
          value={manualModel}
          onChange={(e) => setManualModel(e.target.value)}
        />
        <button
          type="button"
          className="llm-button"
          onClick={addManualModel}
          disabled={busy || !manualModel.trim()}
        >
          Add
        </button>
      </div>
      {error && <p className="auth-error">{error}</p>}
      <div className="llm-actions">
        <button
          className="auth-button"
          type="button"
          onClick={finish}
          disabled={busy}
        >
          {busy
            ? "Checking…"
            : selected.size
              ? `Enable ${selected.size} model${selected.size === 1 ? "" : "s"}`
              : "Done"}
        </button>
        {unverified && provider && (
          <button
            type="button"
            className="llm-button llm-button--ghost"
            onClick={() => onFinished(provider, unverified)}
          >
            Continue anyway
          </button>
        )}
        {unverified && (
          <button
            type="button"
            className="llm-button llm-button--ghost"
            onClick={() => {
              setUnverified(null);
              setError(null);
              setStep("configure");
            }}
          >
            Change key or URL
          </button>
        )}
      </div>
    </div>
  );
}
