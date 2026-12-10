"use client";

import { useState } from "react";

import { DiffFile, DiffHunk } from "@/lib/agent";

function lineClass(line: string) {
  if (line.startsWith("+")) return "diff-line diff-line--add";
  if (line.startsWith("-")) return "diff-line diff-line--del";
  if (line.startsWith("\\")) return "diff-line diff-line--meta";
  return "diff-line";
}

/** Line numbers for each hunk line, from the @@ -a,b +c,d @@ header. */
function numbered(hunk: DiffHunk) {
  const match = hunk.header.match(/@@ -(\d+)(?:,\d+)? \+(\d+)/);
  let oldNo = match ? Number(match[1]) : 0;
  let newNo = match ? Number(match[2]) : 0;
  return hunk.lines.map((line) => {
    if (line.startsWith("+")) return { line, old: "", new: String(newNo++) };
    if (line.startsWith("-")) return { line, old: String(oldNo++), new: "" };
    if (line.startsWith("\\")) return { line, old: "", new: "" };
    return { line, old: String(oldNo++), new: String(newNo++) };
  });
}

export function HunkView({ hunk, onRevert, busy }: { hunk: DiffHunk; onRevert?: () => void; busy?: boolean }) {
  return (
    <div className="diff-hunk">
      <div className="diff-hunk__header">
        <span>{hunk.header}</span>
        {onRevert && (
          <button type="button" className="llm-button llm-button--ghost diff-revert" onClick={onRevert} disabled={busy}>
            Revert
          </button>
        )}
      </div>
      <table className="diff-table">
        <tbody>
          {numbered(hunk).map((row, n) => (
            <tr key={n} className={lineClass(row.line)}>
              <td className="diff-no">{row.old}</td>
              <td className="diff-no">{row.new}</td>
              <td className="diff-text">{row.line || " "}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function FileDiffView({
  file,
  onRevertHunk,
  onRevertFile,
  onOpen,
  busy,
  defaultOpen = true,
}: {
  file: DiffFile;
  onRevertHunk?: (index: number) => void;
  onRevertFile?: () => void;
  onOpen?: () => void;
  busy?: boolean;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="diff-file">
      <header className="diff-file__header">
        <button type="button" className="diff-file__toggle" onClick={() => setOpen(!open)}>
          {open ? "▾" : "▸"}
        </button>
        <span className={`diff-status diff-status--${file.status}`}>{file.status[0].toUpperCase()}</span>
        <button type="button" className="diff-file__path" onClick={onOpen} title="Open file">
          {file.oldPath ? `${file.oldPath} → ` : ""}
          {file.path}
        </button>
        <span className="diff-count diff-count--add">+{file.additions}</span>
        <span className="diff-count diff-count--del">−{file.deletions}</span>
        {onRevertFile && (
          <button type="button" className="llm-button llm-button--ghost" onClick={onRevertFile} disabled={busy}>
            Revert file
          </button>
        )}
      </header>
      {open && (
        <div className="diff-file__body">
          {file.status === "binary" && <p className="auth-hint">Binary file changed.</p>}
          {file.truncated && <p className="auth-hint">Diff too large to show. Open the file to see it.</p>}
          {file.hunks.map((hunk, index) => (
            <HunkView
              key={index}
              hunk={hunk}
              busy={busy}
              onRevert={onRevertHunk && file.status === "modified" ? () => onRevertHunk(index) : undefined}
            />
          ))}
        </div>
      )}
    </section>
  );
}

/** Mini diff from a unified diff string (tool cards). */
export function UnifiedDiff({ text }: { text: string }) {
  const lines = text.split("\n").filter((l) => !l.startsWith("---") && !l.startsWith("+++"));
  const hunks: DiffHunk[] = [];
  for (const line of lines) {
    if (line.startsWith("@@")) hunks.push({ header: line, lines: [] });
    else if (hunks.length && line !== "") hunks[hunks.length - 1].lines.push(line);
  }
  if (!hunks.length) return null;
  return (
    <div className="diff-mini">
      {hunks.map((hunk, n) => (
        <HunkView key={n} hunk={hunk} />
      ))}
    </div>
  );
}
