import Link from "next/link";
import { notFound } from "next/navigation";

import { BenchShell, ProvenanceBadge, Stat } from "@/components/benchmarks/BenchShell";
import { GATE_LABEL, GateVerdict } from "@/lib/agent";
import { formatCost, formatDate, formatDuration, formatTokens, taskLabel, testCounts, verdictOf } from "@/lib/benchmarks";
import { loadSnapshot, loadSnapshots } from "@/lib/benchmarks.server";

export const dynamicParams = false;

export function generateStaticParams() {
  return loadSnapshots().map(({ snapshot }) => ({ run: snapshot.id }));
}

export async function generateMetadata(props: { params: Promise<{ run: string }> }) {
  const params = await props.params;
  const loaded = loadSnapshot(params.run);
  return { title: loaded ? `${loaded.snapshot.name} · Benchmarks · MPM Build` : "Benchmarks · MPM Build" };
}

const VERDICT_ORDER: (GateVerdict | "none")[] = ["passed", "failed", "infra", "unverified", "no_changes", "none"];

export default async function BenchmarkRunPage(props: { params: Promise<{ run: string }> }) {
  const params = await props.params;
  const loaded = loadSnapshot(params.run);
  if (!loaded) notFound();
  const { snapshot, verified, file } = loaded;
  const s = snapshot.summary;
  const project = snapshot.project;

  return (
    <BenchShell crumbs={[{ label: "Benchmarks", href: "/benchmarks" }, { label: snapshot.name }]}>
      <div className="settings-page__header">
        <div>
          <h1 className="settings-page__title">{snapshot.name}</h1>
          {snapshot.description && <p className="auth-hint bench-lede">{snapshot.description}</p>}
        </div>
        <ProvenanceBadge verified={verified} />
      </div>

      <section className="bench-provenance">
        <p>
          <span className="bench-provenance__k">Run</span> {formatDate(s.startedAt)} → {formatDate(s.endedAt)}
        </p>
        <p>
          <span className="bench-provenance__k">Model</span> {snapshot.models.join(", ") || "not recorded"}
        </p>
        <p>
          <span className="bench-provenance__k">Project</span> {project.name}
          {project.remoteUrl && <> · <code className="rt-inline">{project.remoteUrl}</code></>} · base{" "}
          <code className="rt-inline">{project.baseBranch}</code>
        </p>
        {project.testCommand && (
          <p>
            <span className="bench-provenance__k">Tests</span> <code className="rt-inline">{project.testCommand}</code>
          </p>
        )}
        <p>
          <span className="bench-provenance__k">Snapshot</span> exported {formatDate(snapshot.recordedAt)}
          {snapshot.mpmCommit && <> · MPM <code className="rt-inline">{snapshot.mpmCommit.slice(0, 10)}</code></>} ·{" "}
          <code className="rt-inline">{file}</code>
        </p>
        <p>
          <span className="bench-provenance__k">SHA-256</span> <code className="rt-inline bench-digest">{snapshot.digest}</code>
        </p>
      </section>

      <div className="bench-stats">
        <Stat label="Verified by tests" value={`${s.passed}/${s.tasks}`} hint={s.passRate != null ? `${Math.round(s.passRate * 100)}% of gated tasks` : undefined} />
        <Stat label="Recovery rounds" value={s.recoveryRounds} hint="gate sent evidence back" />
        <Stat label="Model calls" value={s.modelCalls} hint={`${s.toolCalls} tool calls`} />
        <Stat
          label="Tokens"
          value={formatTokens(s.inputTokens + s.outputTokens)}
          hint={
            s.tokensReportedFor != null && s.tokensReportedFor < s.tasks
              ? `${s.tokensReportedFor} of ${s.tasks} tasks; the rest not reported by the provider`
              : s.inputTokens
                ? `${Math.round((s.cacheReadTokens / s.inputTokens) * 100)}% of input from cache`
                : undefined
          }
        />
        <Stat label="Cost" value={formatCost(s.costUsd)} hint={s.tasks ? `${formatCost(s.costUsd / s.tasks)} per task` : undefined} />
        <Stat label="Agent time" value={formatDuration(s.agentSeconds)} hint={s.pullRequests ? `${s.pullRequests} PRs opened` : undefined} />
      </div>

      <div className="bench-verdicts" aria-label="Verdicts">
        {VERDICT_ORDER.filter((v) => s.verdicts[v]).map((v) => (
          <span
            key={v}
            className={`bench-verdicts__seg bench-verdicts__seg--${v === "none" ? "unknown" : GATE_LABEL[v as GateVerdict].tone}`}
            style={{ flexGrow: s.verdicts[v] }}
            title={`${v === "none" ? "No verdict" : GATE_LABEL[v as GateVerdict].label}: ${s.verdicts[v]}`}
          >
            {v === "none" ? "No verdict" : GATE_LABEL[v as GateVerdict].label} · {s.verdicts[v]}
          </span>
        ))}
      </div>

      <div className="bench-table-wrap">
        <table className="bench-table">
          <thead>
            <tr>
              <th>Task</th>
              <th>Verdict</th>
              <th className="num">Tests before</th>
              <th className="num">Tests after</th>
              <th className="num">Rounds</th>
              <th className="num">Model calls</th>
              <th className="num">Tokens</th>
              <th className="num">Cost</th>
              <th className="num">Time</th>
              <th>Change</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {snapshot.tasks.map((task) => {
              const verdict = verdictOf(task);
              const label = taskLabel(task);
              return (
                <tr key={task.id}>
                  <td className="bench-table__task">
                    <Link href={`/benchmarks/${snapshot.id}/${task.id}`}>
                      {label.key && <span className="bench-key">{label.key}</span>}
                      {label.title}
                    </Link>
                  </td>
                  <td>
                    {verdict ? (
                      <span className={`llm-badge llm-badge--${GATE_LABEL[verdict].tone}`}>{GATE_LABEL[verdict].label}</span>
                    ) : (
                      <span className="llm-badge llm-badge--unknown">{task.status}</span>
                    )}
                  </td>
                  <td className="num">{testCounts(task.task?.baseline)}</td>
                  <td className="num">{testCounts(task.task?.gate?.after)}</td>
                  <td className="num">{task.task?.rounds ?? 0}</td>
                  <td className="num">{task.usage.modelCalls}</td>
                  <td className="num">
                    {task.usage.tokensReported === false ? (
                      <span className="auth-hint" title="The provider didn't report token counts for this task.">n/r</span>
                    ) : (
                      formatTokens(task.usage.inputTokens + task.usage.outputTokens)
                    )}
                  </td>
                  <td className="num">{formatCost(task.usage.costUsd)}</td>
                  <td className="num">{formatDuration(task.durationSeconds)}</td>
                  <td>
                    {task.diff ? (
                      <span className="bench-diffstat">
                        {task.diff.files.length} file{task.diff.files.length === 1 ? "" : "s"}{" "}
                        <span className="diff-count diff-count--add">+{task.diff.additions}</span>
                        <span className="diff-count diff-count--del">−{task.diff.deletions}</span>
                      </span>
                    ) : (
                      <span className="auth-hint">–</span>
                    )}
                  </td>
                  <td className="bench-table__actions">
                    <Link href={`/benchmarks/${snapshot.id}/${task.id}`} className="llm-button llm-button--ghost">
                      Replay
                    </Link>
                    {task.delivery?.prUrl && (
                      <a href={task.delivery.prUrl} target="_blank" rel="noreferrer" className="llm-button llm-button--ghost">
                        PR #{task.delivery.prNumber} ↗
                      </a>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </BenchShell>
  );
}
