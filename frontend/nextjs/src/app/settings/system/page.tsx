"use client";

import { useEffect, useState } from "react";

import { UsageRow, formatTokens, llmApi } from "@/lib/llm";

interface SystemStatus {
  version: string;
  database: { ok: boolean; backend: string };
  redis: { ok: boolean; configured: boolean; worker?: { ok: boolean; lastSeenSecondsAgo: number | null } };
  projectsDir: string | null;
}

function Status({ ok, label }: { ok: boolean | null; label: string }) {
  return (
    <span className={`llm-badge llm-badge--${ok === null ? "unknown" : ok ? "yes" : "no"}`}>
      {label} {ok === null ? "–" : ok ? "✓" : "✗"}
    </span>
  );
}

export default function SystemSettingsPage() {
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [usage, setUsage] = useState<UsageRow[] | null>(null);
  const [days, setDays] = useState(30);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch("/api/system/status", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then(setStatus)
      .catch((err: Error) => setError(err.message));
  }, []);

  useEffect(() => {
    llmApi
      .usage(days)
      .then((r) => setUsage(r.models))
      .catch((err: Error) => setError(err.message));
  }, [days]);

  const totalCost = usage?.reduce((sum, row) => sum + (row.costUsd ?? 0), 0) ?? 0;

  return (
    <div className="settings-page">
      <h2 className="settings-page__title">System & usage</h2>
      {status && (
        <section className="llm-card">
          <p>
            <Status ok={status.database.ok} label={`Database (${status.database.backend})`} />{" "}
            <Status ok={status.redis.configured ? status.redis.ok : null} label="Redis" />{" "}
            <Status ok={status.redis.worker ? status.redis.worker.ok : null} label="Worker" />
          </p>
          <p className="auth-hint">
            Version {status.version}
            {status.projectsDir ? ` · projects folder mounted at ${status.projectsDir}` : " · no projects folder mounted"}
            {status.redis.worker?.lastSeenSecondsAgo != null &&
              ` · worker seen ${status.redis.worker.lastSeenSecondsAgo}s ago`}
          </p>
        </section>
      )}

      <div className="settings-page__header">
        <h2 className="settings-page__subtitle">LLM usage</h2>
        <select className="auth-input llm-days" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          <option value={1}>Last 24 hours</option>
          <option value={7}>Last 7 days</option>
          <option value={30}>Last 30 days</option>
          <option value={365}>Last year</option>
        </select>
      </div>
      {usage && usage.length === 0 && <p className="auth-hint">No LLM calls in this period.</p>}
      {usage && usage.length > 0 && (
        <table className="llm-table">
          <thead>
            <tr>
              <th>Model</th>
              <th>Calls (ok)</th>
              <th>Input</th>
              <th>Output</th>
              <th>Cost</th>
            </tr>
          </thead>
          <tbody>
            {usage.map((row) => (
              <tr key={`${row.provider}/${row.model}`}>
                <td className="llm-table__model">
                  {row.provider} / {row.model}
                </td>
                <td>
                  {row.calls} ({row.successfulCalls})
                </td>
                <td>{formatTokens(row.inputTokens)}</td>
                <td>{formatTokens(row.outputTokens)}</td>
                <td>{row.costUsd === null ? "set prices" : `$${row.costUsd.toFixed(row.costUsd < 0.01 ? 6 : 4)}`}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <td colSpan={4}>Total (models with prices)</td>
              <td>${totalCost.toFixed(4)}</td>
            </tr>
          </tfoot>
        </table>
      )}
      {error && <p className="auth-error">{error}</p>}
    </div>
  );
}
