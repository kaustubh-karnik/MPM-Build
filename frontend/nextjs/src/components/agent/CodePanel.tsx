"use client";

import { useCallback, useEffect, useMemo, useState } from "react";

import { FileDiffView } from "@/components/agent/DiffView";
import { AgentSession, DiffResult, FileContent, TestRun, ToolItem, agentApi, describeTool } from "@/lib/agent";

// ---------------------------------------------------------------- changes


export function ChangesView({
  session,
  version,
  locked,
  onOpenFile,
}: {
  session: AgentSession;
  version: number;
  locked: boolean;
  onOpenFile: (path: string) => void;
}) {
  const [diff, setDiff] = useState<DiffResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setDiff(await agentApi.diff(session.id));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [session.id]);

  useEffect(() => {
    const timer = setTimeout(() => void load(), 300); // coalesce bursts of edits
    return () => clearTimeout(timer);
  }, [load, version]);

  const revert = async (path: string, hunkIndex?: number) => {
    const what = hunkIndex === undefined ? `all changes to ${path}` : `this change in ${path}`;
    if (!window.confirm(`Revert ${what}? The agent is told about it.`)) return;
    setBusy(true);
    try {
      await agentApi.revert(session.id, path, hunkIndex);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  if (!diff) return <p className="auth-hint ws-pad">{error ?? "Loading changes…"}</p>;
  return (
    <div className="ws-scroll ws-pad">
      <div className="changes__summary">
        <span>
          {diff.files.length} file{diff.files.length === 1 ? "" : "s"} changed on <code className="rt-inline">{session.branch}</code>
        </span>
        <span className="diff-count diff-count--add">+{diff.additions}</span>
        <span className="diff-count diff-count--del">−{diff.deletions}</span>
        <button type="button" className="llm-button llm-button--ghost" onClick={() => void load()}>
          Refresh
        </button>
      </div>
      {locked && diff.files.length > 0 && <p className="auth-hint">Reverting is available when the agent isn&apos;t working.</p>}
      {error && <p className="auth-error">{error}</p>}
      {diff.files.length === 0 && <p className="auth-hint">No changes yet. Edits the agent makes appear here for review.</p>}
      {diff.files.map((file) => (
        <FileDiffView
          key={file.path}
          file={file}
          busy={busy || locked}
          onOpen={() => onOpenFile(file.path)}
          onRevertFile={locked ? undefined : () => void revert(file.path)}
          onRevertHunk={locked ? undefined : (index) => void revert(file.path, index)}
        />
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- files

interface TreeNode {
  name: string;
  path: string;
  children: Map<string, TreeNode>;
  isFile: boolean;
}

function buildTree(files: string[]): TreeNode {
  const root: TreeNode = { name: "", path: "", children: new Map(), isFile: false };
  for (const file of files) {
    let node = root;
    const parts = file.split("/");
    parts.forEach((part, index) => {
      const path = parts.slice(0, index + 1).join("/");
      if (!node.children.has(part)) node.children.set(part, { name: part, path, children: new Map(), isFile: index === parts.length - 1 });
      node = node.children.get(part)!;
    });
  }
  return root;
}

function TreeView({
  node,
  depth,
  changed,
  selected,
  onSelect,
  open,
  toggle,
}: {
  node: TreeNode;
  depth: number;
  changed: Record<string, string>;
  selected: string | null;
  onSelect: (path: string) => void;
  open: Set<string>;
  toggle: (path: string) => void;
}) {
  const entries = Array.from(node.children.values()).sort((a, b) =>
    a.isFile === b.isFile ? a.name.localeCompare(b.name) : a.isFile ? 1 : -1,
  );
  return (
    <>
      {entries.map((child) => {
        const dirChanged = !child.isFile && Object.keys(changed).some((p) => p.startsWith(child.path + "/"));
        const mark = changed[child.path];
        return (
          <div key={child.path}>
            <button
              type="button"
              className={`tree-row ${selected === child.path ? "tree-row--selected" : ""} ${mark ? `tree-row--${mark}` : ""}`}
              style={{ paddingLeft: 8 + depth * 14 }}
              onClick={() => (child.isFile ? onSelect(child.path) : toggle(child.path))}
            >
              <span className="tree-row__icon">{child.isFile ? "·" : open.has(child.path) ? "▾" : "▸"}</span>
              <span className="tree-row__name">{child.name}</span>
              {(mark || dirChanged) && <span className="tree-row__mark">{mark ? mark[0].toUpperCase() : "•"}</span>}
            </button>
            {!child.isFile && open.has(child.path) && (
              <TreeView node={child} depth={depth + 1} changed={changed} selected={selected} onSelect={onSelect} open={open} toggle={toggle} />
            )}
          </div>
        );
      })}
    </>
  );
}

export function FileTree({
  session,
  version,
  selected,
  onSelect,
}: {
  session: AgentSession;
  version: number;
  selected: string | null;
  onSelect: (path: string) => void;
}) {
  const [files, setFiles] = useState<string[]>([]);
  const [changed, setChanged] = useState<Record<string, string>>({});
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [filter, setFilter] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      agentApi
        .files(session.id)
        .then((r) => {
          const deleted = Object.entries(r.changed).filter(([, s]) => s === "deleted").map(([p]) => p);
          setFiles([...r.files, ...deleted]);
          setChanged(r.changed);
          setError(null);
        })
        .catch((err: Error) => setError(err.message));
    }, 300);
    return () => clearTimeout(timer);
  }, [session.id, version]);

  const visible = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    return needle ? files.filter((f) => f.toLowerCase().includes(needle)).slice(0, 300) : files;
  }, [files, filter]);
  const tree = useMemo(() => buildTree(visible), [visible]);
  const toggle = (path: string) => {
    const next = new Set(open);
    if (next.has(path)) next.delete(path);
    else next.add(path);
    setOpen(next);
  };

  return (
    <div className="tree">
      <input className="auth-input tree__filter" placeholder="Filter files" value={filter} onChange={(e) => setFilter(e.target.value)} />
      {error && <p className="auth-error ws-pad">{error}</p>}
      <div className="tree__rows">
        {filter.trim()
          ? visible.map((path) => (
              <button
                key={path}
                type="button"
                className={`tree-row ${selected === path ? "tree-row--selected" : ""} ${changed[path] ? `tree-row--${changed[path]}` : ""}`}
                onClick={() => onSelect(path)}
              >
                <span className="tree-row__name">{path}</span>
              </button>
            ))
          : <TreeView node={tree} depth={0} changed={changed} selected={selected} onSelect={onSelect} open={open} toggle={toggle} />}
      </div>
    </div>
  );
}

export function FileViewer({ session, path, version }: { session: AgentSession; path: string; version: number }) {
  const [file, setFile] = useState<FileContent | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setError(null);
    agentApi
      .file(session.id, path)
      .then(setFile)
      .catch((err: Error) => setError(err.message));
  }, [session.id, path, version]);

  if (error) return <p className="auth-error ws-pad">{error}</p>;
  if (!file) return <p className="auth-hint ws-pad">Loading…</p>;
  if (file.binary) return <p className="auth-hint ws-pad">Binary file ({file.size} bytes).</p>;
  const lines = (file.content ?? "").split("\n");
  return (
    <div className="ws-scroll">
      <div className="viewer__path">
        {file.path}
        {file.deleted && <span className="notice--warn"> (deleted in this session; showing the original)</span>}
        {file.truncated && <span className="auth-hint"> (first 1 MB)</span>}
      </div>
      <table className="viewer">
        <tbody>
          {lines.map((line, n) => (
            <tr key={n}>
              <td className="viewer__no">{n + 1}</td>
              <td className="viewer__text">{line || " "}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------- terminal & tests

export function TerminalView({ entries }: { entries: ToolItem[] }) {
  if (!entries.length) return <p className="auth-hint ws-pad">Commands the agent runs appear here.</p>;
  return (
    <div className="terminal">
      {entries.map((entry) => (
        <div key={entry.key} className="terminal__entry">
          <p className="terminal__cmd">
            {describeTool(entry)}
            <span className={`terminal__status terminal__status--${entry.state}`}>
              {entry.state === "running" ? "running…" : entry.summary}
            </span>
          </p>
          <pre className="terminal__out">{entry.output || (entry.state === "running" ? "" : entry.content?.split("\n").slice(1, -1).join("\n"))}</pre>
        </div>
      ))}
    </div>
  );
}

export function TestsView({ runs }: { runs: TestRun[] }) {
  if (!runs.length) return <p className="auth-hint ws-pad">Test runs appear here with their results.</p>;
  return (
    <div className="ws-scroll ws-pad">
      {[...runs].reverse().map((run) => (
        <div key={run.key} className={`test-run test-run--${run.outcome}`}>
          <p className="test-run__head">
            <strong>{run.outcome === "passed" ? "Passed" : run.outcome === "failed" ? "Failed" : run.outcome}</strong>
            {run.passed !== null && (
              <span>
                {run.passed} passed · {run.failed ?? 0} failed
                {run.errors ? ` · ${run.errors} errors` : ""}
                {run.skipped ? ` · ${run.skipped} skipped` : ""}
              </span>
            )}
            <span className="auth-hint">{(run.durationMs / 1000).toFixed(1)}s</span>
          </p>
          <code className="rt-inline">{run.command}</code>
          {run.failingTests.length > 0 && (
            <ul className="rt-list">
              {run.failingTests.map((t) => (
                <li key={t}>
                  <code className="rt-inline">{t}</code>
                </li>
              ))}
            </ul>
          )}
        </div>
      ))}
    </div>
  );
}
