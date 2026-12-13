"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { FormEvent, useCallback, useEffect, useState } from "react";

import { BrowseResult, Project, agentApi } from "@/lib/agent";
import { llmApi } from "@/lib/llm";

function FolderPicker({ onCreated }: { onCreated: (project: Project) => void }) {
  const [browse, setBrowse] = useState<BrowseResult | null>(null);
  const [manualPath, setManualPath] = useState("");
  const [initGit, setInitGit] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const open = useCallback((path?: string) => {
    setError(null);
    agentApi
      .browse(path)
      .then(setBrowse)
      .catch((err: Error) => setError(err.message));
  }, []);

  useEffect(() => open(), [open]);

  async function add(path: string) {
    setBusy(true);
    setError(null);
    try {
      onCreated(await agentApi.createProject({ source: "local", path, initGit }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="llm-wizard">
      {browse && (
        <>
          <p className="auth-hint">
            {browse.mounted
              ? "Folders in your projects folder (MPM_HOST_PROJECTS_DIR)."
              : "Folders on this machine. In Docker, only the mounted projects folder is visible."}
          </p>
          <div className="browse__path">
            <code className="rt-inline">{browse.absolutePath}</code>
            {browse.parent !== null && (
              <button type="button" className="llm-button llm-button--ghost" onClick={() => open(browse.parent ?? "")}>
                Up
              </button>
            )}
            {browse.path && (
              <button type="button" className="llm-button" disabled={busy} onClick={() => void add(browse.absolutePath)}>
                Use this folder
              </button>
            )}
          </div>
          <div className="llm-model-picker">
            {browse.entries.length === 0 && <p className="auth-hint ws-pad">No folders here.</p>}
            {browse.entries.map((entry) => (
              <div key={entry.path} className="llm-model-option">
                <button type="button" className="browse__name" onClick={() => open(browse.path ? `${browse.path}/${entry.name}` : entry.name)}>
                  📁 {entry.name}
                </button>
                {entry.isGitRepo && <span className="llm-badge llm-badge--yes">git</span>}
                <button type="button" className="llm-button llm-button--ghost" disabled={busy} onClick={() => void add(entry.path)}>
                  Add
                </button>
              </div>
            ))}
          </div>
        </>
      )}
      <form
        className="llm-inline-form"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          if (manualPath.trim()) void add(manualPath.trim());
        }}
      >
        <input className="auth-input" placeholder="Or type a path" value={manualPath} onChange={(e) => setManualPath(e.target.value)} />
        <button type="submit" className="llm-button" disabled={busy || !manualPath.trim()}>
          Add
        </button>
      </form>
      <label className="browse__check">
        <input type="checkbox" checked={initGit} onChange={(e) => setInitGit(e.target.checked)} /> If the folder isn&apos;t a git
        repository yet, initialise one (with an initial commit)
      </label>
      {error && <p className="auth-error">{error}</p>}
    </div>
  );
}

function GitClone({ onCreated }: { onCreated: (project: Project) => void }) {
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onCreated(await agentApi.createProject({ source: "git", url: url.trim(), branch: branch.trim() || undefined }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="llm-wizard" onSubmit={submit}>
      <label className="auth-label">
        Repository URL
        <input className="auth-input" placeholder="https://github.com/owner/repo.git" value={url} onChange={(e) => setUrl(e.target.value)} required />
      </label>
      <label className="auth-label">
        Branch (optional; default branch if empty)
        <input className="auth-input" value={branch} onChange={(e) => setBranch(e.target.value)} />
      </label>
      <p className="auth-hint">Public repositories for now; private ones work once GitHub is connected (next phase).</p>
      {error && <p className="auth-error">{error}</p>}
      <div className="llm-actions">
        <button type="submit" className="auth-button" disabled={busy || !url.trim()}>
          {busy ? "Cloning…" : "Clone"}
        </button>
      </div>
    </form>
  );
}

export default function ProjectsPage() {
  const router = useRouter();
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [adding, setAdding] = useState<"folder" | "git" | null>(null);
  const [env, setEnv] = useState<{ sandbox: string; isolated: boolean; problem: string | null } | null>(null);
  const [hasMain, setHasMain] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    agentApi
      .projects()
      .then((list) => {
        setProjects(list);
        if (!list.length) setAdding("folder");
      })
      .catch((err: Error) => setError(err.message));
    agentApi.environment().then(setEnv).catch(() => undefined);
    llmApi
      .roles()
      .then((r) => setHasMain((r.assignments.main ?? []).length > 0))
      .catch(() => undefined);
  }, []);

  return (
    <div className="projects">
      <header className="projects__top">
        <span className="projects__brand">◈ MPM</span>
        <nav className="projects__nav">
          <Link href="/projects">Projects</Link>
          <Link href="/settings/models">Settings</Link>
          <Link href="/settings/integrations">Integrations</Link>
          <Link href="/benchmarks">Benchmarks</Link>
        </nav>
      </header>
      <main className="settings-page projects__main">
        <div className="settings-page__header">
          <div>
            <h1 className="settings-page__title">Projects</h1>
            <p className="auth-hint">Repositories MPM can work on. Each chat runs on its own branch in its own worktree.</p>
          </div>
          {!adding && (
            <button type="button" className="auth-button" onClick={() => setAdding("folder")}>
              Add project
            </button>
          )}
        </div>
        {!hasMain && (
          <p className="llm-banner">
            No model is assigned to the Main role yet. <Link href="/settings/models">Connect an LLM</Link> before starting a session.
          </p>
        )}
        {env && !env.isolated && (
          <p className="llm-banner">
            {env.problem ||
              "Commands run directly on this machine (no Docker sandbox found). Fine for trying MPM locally; use Docker for isolation."}
          </p>
        )}
        {adding && (
          <section className="llm-card">
            <div className="tabs">
              <button type="button" className={`tab ${adding === "folder" ? "tab--active" : ""}`} onClick={() => setAdding("folder")}>
                Local folder
              </button>
              <button type="button" className={`tab ${adding === "git" ? "tab--active" : ""}`} onClick={() => setAdding("git")}>
                Clone from git
              </button>
              <span className="composer__spacer" />
              {projects && projects.length > 0 && (
                <button type="button" className="llm-button llm-button--ghost" onClick={() => setAdding(null)}>
                  Cancel
                </button>
              )}
            </div>
            {adding === "folder" ? (
              <FolderPicker onCreated={(p) => router.push(`/projects/${p.id}`)} />
            ) : (
              <GitClone onCreated={(p) => router.push(`/projects/${p.id}`)} />
            )}
          </section>
        )}
        {error && <p className="auth-error">{error}</p>}
        <div className="project-grid">
          {projects?.map((project) => (
            <Link key={project.id} href={`/projects/${project.id}`} className="project-card">
              <p className="project-card__name">{project.name}</p>
              <p className="auth-hint project-card__path">{project.source === "git" ? project.remoteUrl : project.repoPath}</p>
              <p className="project-card__meta">
                <span className="llm-badge llm-badge--unknown">{project.baseBranch}</span>
                {(project.profile.languages ?? []).slice(0, 3).map((lang) => (
                  <span key={lang} className="llm-badge llm-badge--unknown">
                    {lang}
                  </span>
                ))}
                <span className="auth-hint">
                  {project.sessionCount} session{project.sessionCount === 1 ? "" : "s"}
                </span>
              </p>
            </Link>
          ))}
        </div>
      </main>
    </div>
  );
}
