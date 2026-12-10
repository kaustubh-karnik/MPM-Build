"use client";

import { useEffect, useMemo, useState } from "react";

import { CapabilityBadge, TestSteps } from "@/components/llm/TestSteps";
import { LlmModel, Provider, TestResult, formatTokens, llmApi } from "@/lib/llm";

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function PriceInput({ model, field, onSaved }: { model: LlmModel; field: "inputPricePerMtok" | "outputPricePerMtok"; onSaved: (m: LlmModel) => void }) {
  const [value, setValue] = useState(model[field]?.toString() ?? "");
  async function save() {
    const parsed = value.trim() === "" ? null : Number(value);
    if (parsed !== null && (Number.isNaN(parsed) || parsed < 0)) return;
    if (parsed === model[field]) return;
    onSaved(await llmApi.updateModel(model.id, { [field]: parsed }));
  }
  return (
    <input
      className="llm-price"
      inputMode="decimal"
      placeholder="—"
      value={value}
      onChange={(e) => setValue(e.target.value)}
      onBlur={save}
      aria-label={field === "inputPricePerMtok" ? "Input price per million tokens" : "Output price per million tokens"}
    />
  );
}

const EFFORTS = ["none", "minimal", "low", "medium", "high"];

function ReasoningInputs({ model, onSaved }: { model: LlmModel; onSaved: (m: LlmModel) => void }) {
  const carry = model.carryReasoning === null ? "auto" : model.carryReasoning ? "on" : "off";
  return (
    <div className="llm-reasoning">
      <select
        className="llm-price"
        value={model.reasoningEffort ?? ""}
        onChange={async (e) => onSaved(await llmApi.updateModel(model.id, { reasoningEffort: e.target.value }))}
        aria-label="Reasoning effort"
        title="Reasoning effort sent with each request (thinking models). Default: the provider decides."
      >
        <option value="">effort: default</option>
        {EFFORTS.map((effort) => (
          <option key={effort} value={effort}>
            effort: {effort}
          </option>
        ))}
      </select>
      <select
        className="llm-price"
        value={carry}
        onChange={async (e) =>
          onSaved(
            await llmApi.updateModel(model.id, {
              carryReasoning: e.target.value === "auto" ? null : e.target.value === "on",
            }),
          )
        }
        aria-label="Send reasoning back"
        title="Send the model's earlier reasoning back on later calls. Thinking models (DeepSeek, GLM, Qwen) work better with it. Auto: on, except OpenAI, Azure and Anthropic."
      >
        <option value="auto">carry: auto</option>
        <option value="on">carry: on</option>
        <option value="off">carry: off</option>
      </select>
    </div>
  );
}

export function ProviderCard({ provider, onChanged }: { provider: Provider; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [test, setTest] = useState<TestResult | null>(null);
  const [probes, setProbes] = useState<Record<string, TestResult>>({});
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(provider.name);
  const [baseUrl, setBaseUrl] = useState(provider.baseUrl);
  const [apiKey, setApiKey] = useState("");
  const [allModels, setAllModels] = useState<LlmModel[] | null>(null);
  const [filter, setFilter] = useState("");
  const [manualModel, setManualModel] = useState("");
  const [models, setModels] = useState<LlmModel[]>(provider.models);

  // Re-sync when the parent reloads providers (after a test, enable, role change...).
  useEffect(() => setModels(provider.models), [provider.models]);

  async function run(label: string, action: () => Promise<void>) {
    setBusy(label);
    setError(null);
    try {
      await action();
    } catch (err: unknown) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  const replaceModel = (updated: LlmModel) => {
    setModels((prev) => {
      const without = prev.filter((m) => m.id !== updated.id);
      return updated.enabled ? [...without, updated].sort((a, b) => a.modelId.localeCompare(b.modelId)) : without;
    });
    setAllModels((prev) => prev?.map((m) => (m.id === updated.id ? updated : m)) ?? prev);
  };

  const filtered = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    const list = allModels ?? [];
    return (needle ? list.filter((m) => m.modelId.toLowerCase().includes(needle)) : list).slice(0, 200);
  }, [allModels, filter]);

  const status =
    provider.lastTestOk === null ? "untested" : provider.lastTestOk ? "ok" : "failing";

  return (
    <article className={`llm-card ${provider.enabled ? "" : "llm-card--disabled"}`}>
      <header className="llm-card__header">
        <div>
          <h3 className="llm-card__title">
            <span className={`llm-dot llm-dot--${status}`} title={`Last test: ${status}`} />
            {provider.name}
          </h3>
          <p className="llm-card__meta">
            {provider.presetLabel} · {provider.baseUrl}
            {provider.hasApiKey ? ` · key ${provider.apiKeyHint}` : " · no key"}
          </p>
          {provider.lastTestOk === false && provider.lastTestError && (
            <p className="auth-error">{provider.lastTestError}</p>
          )}
        </div>
        <div className="llm-card__actions">
          <button
            type="button"
            className="llm-button"
            disabled={Boolean(busy)}
            onClick={() =>
              run("test", async () => {
                setTest(await llmApi.testProvider(provider.id));
                onChanged();
              })
            }
          >
            {busy === "test" ? "Testing…" : "Test"}
          </button>
          <button type="button" className="llm-button llm-button--ghost" onClick={() => setEditing(!editing)}>
            Edit
          </button>
          <button
            type="button"
            className="llm-button llm-button--ghost"
            disabled={Boolean(busy)}
            onClick={() =>
              run("toggle", async () => {
                await llmApi.updateProvider(provider.id, { enabled: !provider.enabled });
                onChanged();
              })
            }
          >
            {provider.enabled ? "Disable" : "Enable"}
          </button>
          <button
            type="button"
            className="llm-button llm-button--danger"
            disabled={Boolean(busy)}
            onClick={() => {
              if (window.confirm(`Delete ${provider.name}? Its key and models are removed, and it is taken out of any role.`)) {
                run("delete", async () => {
                  await llmApi.deleteProvider(provider.id);
                  onChanged();
                });
              }
            }}
          >
            Delete
          </button>
        </div>
      </header>

      {test && <TestSteps steps={test.steps} />}

      {editing && (
        <form
          className="llm-edit"
          onSubmit={(e) => {
            e.preventDefault();
            run("save", async () => {
              await llmApi.updateProvider(provider.id, {
                name,
                ...(baseUrl !== provider.baseUrl ? { baseUrl } : {}),
                ...(apiKey ? { apiKey } : {}),
              });
              setApiKey("");
              setEditing(false);
              onChanged();
            });
          }}
        >
          <label className="auth-label">
            Name
            <input className="auth-input" value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label className="auth-label">
            Base URL
            <input className="auth-input" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} />
          </label>
          <label className="auth-label">
            Replace API key
            <input
              className="auth-input"
              type="password"
              autoComplete="off"
              placeholder={provider.hasApiKey ? "Leave empty to keep the current key" : "Optional"}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
          </label>
          <div className="llm-actions">
            <button className="llm-button" type="submit" disabled={Boolean(busy)}>
              Save
            </button>
          </div>
        </form>
      )}

      <table className="llm-table">
        <thead>
          <tr>
            <th>Model</th>
            <th>Context</th>
            <th>Capabilities</th>
            <th title="USD per million tokens">$ in / out per 1M</th>
            <th title="Reasoning effort, and whether the model's reasoning is sent back on later calls">Reasoning</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {models.map((model) => (
            <tr key={model.id}>
              <td className="llm-table__model">
                {model.modelId}
                {model.lastProbeError && <div className="auth-error">{model.lastProbeError}</div>}
                {probes[model.id] && <TestSteps steps={probes[model.id].steps} />}
              </td>
              <td>{formatTokens(model.contextWindow)}</td>
              <td>
                <CapabilityBadge value={model.supportsTools} label="tools" />{" "}
                <CapabilityBadge value={model.supportsStreaming} label="stream" />
              </td>
              <td className="llm-table__prices">
                <PriceInput model={model} field="inputPricePerMtok" onSaved={replaceModel} />
                <PriceInput model={model} field="outputPricePerMtok" onSaved={replaceModel} />
              </td>
              <td>
                <ReasoningInputs model={model} onSaved={replaceModel} />
              </td>
              <td className="llm-table__actions">
                <button
                  type="button"
                  className="llm-button"
                  disabled={Boolean(busy)}
                  onClick={() =>
                    run(`probe-${model.id}`, async () => {
                      const result = await llmApi.probeModel(model.id);
                      setProbes((prev) => ({ ...prev, [model.id]: result }));
                      if (result.model) replaceModel(result.model);
                    })
                  }
                >
                  {busy === `probe-${model.id}` ? "Probing…" : "Probe"}
                </button>
                <button
                  type="button"
                  className="llm-button llm-button--ghost"
                  disabled={Boolean(busy)}
                  onClick={() =>
                    run(`off-${model.id}`, async () => {
                      replaceModel(await llmApi.updateModel(model.id, { enabled: false }));
                      onChanged();
                    })
                  }
                >
                  Disable
                </button>
              </td>
            </tr>
          ))}
          {models.length === 0 && (
            <tr>
              <td colSpan={6} className="auth-hint">
                No models enabled. Use “Manage models” to pick some.
              </td>
            </tr>
          )}
        </tbody>
      </table>

      <div className="llm-card__footer">
        {allModels === null ? (
          <button
            type="button"
            className="llm-button llm-button--ghost"
            onClick={() => run("list", async () => setAllModels(await llmApi.models(provider.id)))}
          >
            Manage models ({provider.modelCount})
          </button>
        ) : (
          <div className="llm-manage">
            <div className="llm-inline-form">
              <input
                className="auth-input"
                placeholder={`Search ${allModels.length} models`}
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
              <button type="button" className="llm-button llm-button--ghost" onClick={() => setAllModels(null)}>
                Close
              </button>
            </div>
            <div className="llm-model-picker">
              {filtered.map((model) => (
                <label key={model.id} className="llm-model-option">
                  <input
                    type="checkbox"
                    checked={model.enabled}
                    onChange={(e) =>
                      run(`enable-${model.id}`, async () => {
                        const [updated] = await llmApi.setModelsEnabled(provider.id, [model.id], e.target.checked);
                        if (updated) replaceModel(updated);
                        onChanged();
                      })
                    }
                  />
                  <span className="llm-model-option__id">{model.modelId}</span>
                  <span className="llm-model-option__ctx">{formatTokens(model.contextWindow)}</span>
                </label>
              ))}
            </div>
            <div className="llm-inline-form">
              <input
                className="auth-input"
                placeholder="Add a model by exact name"
                value={manualModel}
                onChange={(e) => setManualModel(e.target.value)}
              />
              <button
                type="button"
                className="llm-button"
                disabled={!manualModel.trim() || Boolean(busy)}
                onClick={() =>
                  run("add", async () => {
                    const added = await llmApi.addModel(provider.id, manualModel.trim());
                    setAllModels((prev) => [...(prev ?? []), added]);
                    replaceModel(added);
                    setManualModel("");
                    onChanged();
                  })
                }
              >
                Add
              </button>
            </div>
          </div>
        )}
      </div>
      {error && <p className="auth-error">{error}</p>}
    </article>
  );
}
