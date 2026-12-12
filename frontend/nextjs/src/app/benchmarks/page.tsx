import Link from "next/link";

import { BenchShell, ProvenanceBadge, Stat } from "@/components/benchmarks/BenchShell";
import { formatCost, formatDate, formatDuration } from "@/lib/benchmarks";
import { loadSnapshots } from "@/lib/benchmarks.server";

export const metadata = { title: "Benchmarks · MPM Build" };

export default function BenchmarksPage() {
  const snapshots = loadSnapshots();
  return (
    <BenchShell crumbs={[{ label: "Benchmarks" }]}>
      <div className="settings-page__header">
        <div>
          <h1 className="settings-page__title">Benchmarks</h1>
          <p className="auth-hint bench-lede">
            Recorded runs of MPM&apos;s task mode. Each snapshot was exported from MPM&apos;s database after a real run:
            the verdicts come from MPM&apos;s own before/after test runs, and every step the agent took can be replayed
            from its event log. Nothing on these pages calls a model.
          </p>
        </div>
      </div>

      {snapshots.length === 0 && (
        <section className="llm-card">
          <p className="llm-card__title">No snapshots yet</p>
          <p className="auth-hint">Run tasks in a project, then export them:</p>
          <pre className="bench-code">
            docker compose exec -T api python -m app.benchmarks export --project &lt;name&gt; --name &quot;My run&quot; \{"\n"}
            {"  "}&gt; frontend/nextjs/benchmarks/my-run.json
          </pre>
          <p className="auth-hint">Rebuild the web app (make up) and the run appears here.</p>
        </section>
      )}

      <div className="bench-list">
        {snapshots.map(({ snapshot, verified }) => {
          const s = snapshot.summary;
          return (
            <Link key={snapshot.id} href={`/benchmarks/${snapshot.id}`} className="bench-card">
              <div className="bench-card__head">
                <div>
                  <p className="bench-card__title">{snapshot.name}</p>
                  <p className="auth-hint">
                    {snapshot.project.name} · {snapshot.models.join(", ") || "model not recorded"} · run {formatDate(s.startedAt)}
                  </p>
                </div>
                <ProvenanceBadge verified={verified} />
              </div>
              {snapshot.description && <p className="bench-card__desc">{snapshot.description}</p>}
              <div className="bench-stats bench-stats--compact">
                <Stat label="Verified" value={`${s.passed}/${s.tasks}`} />
                <Stat label="Recovery rounds" value={s.recoveryRounds} />
                <Stat label="Model calls" value={s.modelCalls} />
                <Stat label="Cost" value={formatCost(s.costUsd)} />
                <Stat label="Agent time" value={formatDuration(s.agentSeconds)} />
              </div>
            </Link>
          );
        })}
      </div>
    </BenchShell>
  );
}
