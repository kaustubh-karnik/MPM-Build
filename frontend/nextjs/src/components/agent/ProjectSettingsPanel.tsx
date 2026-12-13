"use client";

import { FormEvent, useEffect, useState } from "react";

import { RichText } from "@/components/agent/RichText";
import ServicesEditor, { ServiceRow, fromServiceRows, parseEnv, toServiceRows } from "@/components/agent/ServicesEditor";
import { MODE_INFO, Mode, NetworkMode, PermissionRule, Project, ProjectMemory, agentApi } from "@/lib/agent";

export function ProjectSettingsPanel({
  project,
  onSaved,
  onClose,
  onDeleted,
}: {
  project: Project;
  onSaved: (project: Project) => void;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const s = project.settings;
  const [name, setName] = useState(project.name);
  const [baseBranch, setBaseBranch] = useState(project.baseBranch);
  const [branches, setBranches] = useState<string[]>([project.baseBranch]);
  const [mode, setMode] = useState<Mode>(project.defaultMode);
  const [testCommand, setTestCommand] = useState(s.test_command ?? "");
  const [setupCommand, setSetupCommand] = useState(s.setup_command ?? "");
  const [review, setReview] = useState(s.review === false ? "off" : "on");
  const [cleanVerify, setCleanVerify] = useState(s.clean_verify === undefined ? "auto" : s.clean_verify ? "on" : "off");
  const [image, setImage] = useState(s.sandbox_image ?? "");
  const [services, setServices] = useState<ServiceRow[]>(() => toServiceRows(s.services));
  const [network, setNetwork] = useState<NetworkMode>(s.network ?? "on");
  const [networkHosts, setNetworkHosts] = useState((s.network_hosts ?? []).join("\n"));
  const [instructions, setInstructions] = useState(s.instructions ?? "");
  const [envText, setEnvText] = useState(Object.entries(s.env ?? {}).map(([k, v]) => `${k}=${v}`).join("\n"));
  const [rules, setRules] = useState<PermissionRule[]>(s.permission_rules ?? []);
  const [memoryDir, setMemoryDir] = useState(s.memory_dir ?? "");
  const [memorySuggestions, setMemorySuggestions] = useState(s.memory_suggestions !== false);
  const [maxSteps, setMaxSteps] = useState(s.max_steps?.toString() ?? "");
  const [taskBudget, setTaskBudget] = useState(s.task_budget_usd?.toString() ?? "");
  const [memory, setMemory] = useState<ProjectMemory | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    agentApi
      .branches(project.id)
      .then((r) => setBranches(r.branches.length ? r.branches : [project.baseBranch]))
      .catch(() => undefined);
    agentApi
      .projectMemory(project.id)
      .then(setMemory)
      .catch(() => undefined);
  }, [project.id, project.baseBranch]);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const env = parseEnv(envText);
      const saved = await agentApi.updateProject(project.id, {
        name,
        baseBranch,
        defaultMode: mode,
        settings: {
          test_command: testCommand || undefined,
          setup_command: setupCommand || undefined,
          sandbox_image: image || undefined,
          services: fromServiceRows(services),
          review: review === "on" ? undefined : false,
          clean_verify: cleanVerify === "auto" ? undefined : cleanVerify === "on",
          network,
          network_hosts: networkHosts.split(/[\s,]+/).filter(Boolean),
          instructions: instructions || undefined,
          env,
          permission_rules: rules,
          memory_dir: memoryDir.trim() || undefined,
          memory_suggestions: memorySuggestions,
          max_steps: maxSteps.trim() ? Number(maxSteps) : undefined,
          task_budget_usd: taskBudget.trim() ? Number(taskBudget) : undefined,
        },
      });
      setServices(toServiceRows(saved.settings.services));
      setNetworkHosts((saved.settings.network_hosts ?? []).join("\n"));
      onSaved(saved);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    const what = project.source === "git" ? "This deletes MPM's clone and all sessions." : "Your folder is kept; sessions and their worktrees are removed.";
    if (!window.confirm(`Delete project ${project.name}? ${what}`)) return;
    try {
      await agentApi.deleteProject(project.id);
      onDeleted();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <div className="drawer" role="dialog" aria-label="Project settings">
      <form className="drawer__panel" onSubmit={save}>
        <header className="settings-page__header">
          <h2 className="settings-page__title">Project settings</h2>
          <button type="button" className="llm-icon-button" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </header>
        <p className="auth-hint">
          {project.source === "git" ? `Cloned from ${project.remoteUrl}` : project.repoPath}
        </p>
        <label className="auth-label">
          Name
          <input className="auth-input" value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="auth-label">
          Base branch (new sessions start from it)
          <select className="auth-input" value={baseBranch} onChange={(e) => setBaseBranch(e.target.value)}>
            {branches.map((b) => (
              <option key={b} value={b}>
                {b}
              </option>
            ))}
          </select>
        </label>
        <label className="auth-label">
          Default mode for new sessions
          <select className="auth-input" value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
            {(Object.keys(MODE_INFO) as Mode[]).map((m) => (
              <option key={m} value={m}>
                {MODE_INFO[m].label}: {MODE_INFO[m].help}
              </option>
            ))}
          </select>
        </label>
        <label className="auth-label">
          Test command
          <input
            className="auth-input"
            placeholder={project.detectedTestCommand ? `Detected: ${project.detectedTestCommand}` : "e.g. npm test"}
            value={testCommand}
            onChange={(e) => setTestCommand(e.target.value)}
          />
        </label>
        <label className="auth-label">
          Setup command (runs in every new sandbox, after the services are up: install dependencies, run migrations)
          <input
            className="auth-input"
            placeholder="e.g. pip install -r requirements.txt  or  npm ci"
            value={setupCommand}
            onChange={(e) => setSetupCommand(e.target.value)}
          />
        </label>
        <div className="drawer__row">
          <label className="auth-label">
            Sandbox image
            <input className="auth-input" placeholder="mpm-sandbox:latest" value={image} onChange={(e) => setImage(e.target.value)} />
          </label>
          <label className="auth-label">
            Network in sandbox
            <select className="auth-input" value={network} onChange={(e) => setNetwork(e.target.value as NetworkMode)}>
              <option value="packages">Package sites only (recommended)</option>
              <option value="on">Open internet</option>
              <option value="off">Off</option>
            </select>
          </label>
        </div>
        {network === "packages" && (
          <label className="auth-label">
            Other sites commands may reach (one per line, e.g. github.com or *.example.com)
            <textarea className="auth-input drawer__mono" rows={2} value={networkHosts} onChange={(e) => setNetworkHosts(e.target.value)} />
            <span className="auth-hint">
              PyPI, npm, Go, crates.io, RubyGems, Maven, Gradle, Packagist and NuGet are already allowed. Sites where anyone can upload, such as
              github.com, could be used to send your code elsewhere.
            </span>
          </label>
        )}
        <ServicesEditor rows={services} onChange={setServices} />
        <label className="auth-label">
          Confirm finished tasks in a clean environment (catches undeclared dependencies; runs setup and tests again)
          <select className="auth-input" value={cleanVerify} onChange={(e) => setCleanVerify(e.target.value)}>
            <option value="auto">When the tests can run there (default)</option>
            <option value="on">Always</option>
            <option value="off">Never</option>
          </select>
        </label>
        <label className="auth-label">
          Review finished tasks against the ticket (a second model call; can send the task back once)
          <select className="auth-input" value={review} onChange={(e) => setReview(e.target.value)}>
            <option value="on">On (default)</option>
            <option value="off">Off</option>
          </select>
        </label>
        <div className="drawer__row">
          <label className="auth-label">
            Steps before pausing
            <input
              className="auth-input"
              inputMode="numeric"
              placeholder="Default: 60 chat, 200 tasks"
              value={maxSteps}
              onChange={(e) => setMaxSteps(e.target.value)}
            />
          </label>
          <label className="auth-label">
            Task spending limit (USD)
            <input
              className="auth-input"
              inputMode="decimal"
              placeholder="Default: 5 (0 = no limit)"
              value={taskBudget}
              onChange={(e) => setTaskBudget(e.target.value)}
            />
          </label>
        </div>
        <label className="auth-label">
          Extra instructions for the agent (also reads AGENTS.md / CLAUDE.md from the repo)
          <textarea className="auth-input" rows={4} value={instructions} onChange={(e) => setInstructions(e.target.value)} />
        </label>
        <label className="auth-label">
          Environment variables for commands (NAME=value per line; no secrets)
          <textarea className="auth-input drawer__mono" rows={3} value={envText} onChange={(e) => setEnvText(e.target.value)} />
        </label>
        <div className="auth-label">
          Project memory
          <p className="auth-hint">
            Lessons the agent learned and you approved live in the repository, so the team reviews them like code and
            every new session reads them.
          </p>
          <div className="drawer__row">
            <label className="auth-label">
              Folder in the repository
              <input className="auth-input" placeholder=".mpm" value={memoryDir} onChange={(e) => setMemoryDir(e.target.value)} />
            </label>
            <label className="auth-label">
              Suggestions after sessions
              <select
                className="auth-input"
                value={memorySuggestions ? "on" : "off"}
                onChange={(e) => setMemorySuggestions(e.target.value === "on")}
              >
                <option value="on">On: suggest, I approve</option>
                <option value="off">Off</option>
              </select>
            </label>
          </div>
          {memory && (
            <details className="memory-view">
              <summary>
                {memory.path} on {project.baseBranch}
                {memory.content ? "" : " (empty)"}
                {memory.pending.length > 0 && ` · ${memory.pending.length} suggestion${memory.pending.length === 1 ? "" : "s"} waiting in sessions`}
              </summary>
              {memory.content ? (
                <RichText text={memory.content} />
              ) : (
                <p className="auth-hint">Nothing yet. Accepted suggestions are added on the session&apos;s branch and appear here once merged.</p>
              )}
            </details>
          )}
        </div>
        <div className="auth-label">
          Permission rules
          {rules.length === 0 && <p className="auth-hint">None yet. &quot;Always allow&quot; on an approval adds one.</p>}
          {rules.map((rule, n) => (
            <div key={n} className="rule-row">
              <span className={`llm-badge llm-badge--${rule.action === "allow" ? "yes" : "no"}`}>{rule.action}</span>
              <code className="rt-inline">{rule.tool}</code>
              <code className="rule-row__pattern">{rule.pattern}</code>
              <button type="button" className="llm-icon-button" onClick={() => setRules(rules.filter((_, i) => i !== n))} aria-label="Remove rule">
                ✕
              </button>
            </div>
          ))}
        </div>
        {error && <p className="auth-error">{error}</p>}
        <div className="llm-actions">
          <button type="submit" className="auth-button" disabled={busy}>
            {busy ? "Saving…" : "Save"}
          </button>
          <button type="button" className="llm-button llm-button--danger" onClick={() => void remove()}>
            Delete project
          </button>
        </div>
      </form>
    </div>
  );
}
