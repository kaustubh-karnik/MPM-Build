"use client";

import type { ServiceSetting } from "@/lib/agent";

/** One service as the form edits it: everything is text until it is saved. */
export interface ServiceRow {
  name: string;
  image: string;
  port: string;
  memory: string;
  health: string;
  env: string;
}

const PRESETS = [
  { label: "PostgreSQL", image: "postgres:16-alpine" },
  { label: "MySQL", image: "mysql:8" },
  { label: "MariaDB", image: "mariadb:11" },
  { label: "Redis", image: "redis:7-alpine" },
  { label: "MongoDB", image: "mongo:7" },
  { label: "Other", image: "" },
];
const MAX_SERVICES = 4;

export function parseEnv(text: string): Record<string, string> {
  const env: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq < 1) throw new Error(`Environment line "${trimmed}" should be NAME=value.`);
    env[trimmed.slice(0, eq).trim()] = trimmed.slice(eq + 1);
  }
  return env;
}

export function toServiceRows(services: ServiceSetting[] | undefined): ServiceRow[] {
  return (services ?? []).map((s) => ({
    name: s.name ?? "",
    image: s.image,
    port: s.port?.toString() ?? "",
    memory: s.memory_mb?.toString() ?? "",
    health: s.health ?? "",
    env: Object.entries(s.env ?? {})
      .map(([k, v]) => `${k}=${v}`)
      .join("\n"),
  }));
}

/** Empty fields are left out: the server fills in the preset's values. */
export function fromServiceRows(rows: ServiceRow[]): ServiceSetting[] {
  return rows.map((row) => ({
    image: row.image.trim(),
    ...(row.name.trim() && { name: row.name.trim() }),
    ...(row.port.trim() && { port: Number(row.port) }),
    ...(row.memory.trim() && { memory_mb: Number(row.memory) }),
    ...(row.health.trim() && { health: row.health.trim() }),
    env: parseEnv(row.env),
  }));
}

export default function ServicesEditor({ rows, onChange }: { rows: ServiceRow[]; onChange: (rows: ServiceRow[]) => void }) {
  const set = (index: number, change: Partial<ServiceRow>) =>
    onChange(rows.map((row, i) => (i === index ? { ...row, ...change } : row)));

  return (
    <fieldset className="services-editor">
      <legend className="auth-label">Services for tests</legend>
      <p className="auth-hint">
        Databases and caches that start with each sandbox. Tests reach them on localhost or by name, and get DATABASE_URL, REDIS_URL or
        MONGODB_URI. Each session has its own, so use throwaway passwords only.
      </p>
      {rows.map((row, n) => (
        <div key={n} className="services-editor__item">
          <div className="drawer__row">
            <label className="auth-label">
              Image
              <input className="auth-input" placeholder="postgres:16-alpine" required value={row.image} onChange={(e) => set(n, { image: e.target.value })} />
            </label>
            <label className="auth-label">
              Name
              <input className="auth-input" placeholder="from the image" value={row.name} onChange={(e) => set(n, { name: e.target.value })} />
            </label>
            <label className="auth-label">
              Port
              <input className="auth-input" inputMode="numeric" placeholder="default" value={row.port} onChange={(e) => set(n, { port: e.target.value })} />
            </label>
          </div>
          <details>
            <summary>Variables, health check and memory</summary>
            <label className="auth-label">
              Variables (NAME=value per line)
              <textarea className="auth-input drawer__mono" rows={2} value={row.env} onChange={(e) => set(n, { env: e.target.value })} />
            </label>
            <div className="drawer__row">
              <label className="auth-label">
                Health check command
                <input className="auth-input" placeholder="default: the port is open" value={row.health} onChange={(e) => set(n, { health: e.target.value })} />
              </label>
              <label className="auth-label">
                Memory (MB)
                <input className="auth-input" inputMode="numeric" placeholder="512" value={row.memory} onChange={(e) => set(n, { memory: e.target.value })} />
              </label>
            </div>
          </details>
          <button type="button" className="llm-button llm-button--ghost" onClick={() => onChange(rows.filter((_, i) => i !== n))}>
            Remove {row.name || row.image || "service"}
          </button>
        </div>
      ))}
      {rows.length < MAX_SERVICES && (
        <div className="services-editor__add">
          {PRESETS.map((preset) => (
            <button
              key={preset.label}
              type="button"
              className="llm-button llm-button--ghost"
              onClick={() => onChange([...rows, { name: "", image: preset.image, port: "", memory: "", health: "", env: "" }])}
            >
              + {preset.label}
            </button>
          ))}
        </div>
      )}
    </fieldset>
  );
}
