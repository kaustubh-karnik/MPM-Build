import { notFound } from "next/navigation";

import { BenchShell } from "@/components/benchmarks/BenchShell";
import { ReplayView } from "@/components/benchmarks/ReplayView";
import { taskLabel } from "@/lib/benchmarks";
import { loadSnapshot, loadSnapshots } from "@/lib/benchmarks.server";

export const dynamicParams = false;

export function generateStaticParams() {
  return loadSnapshots().flatMap(({ snapshot }) => snapshot.tasks.map((task) => ({ run: snapshot.id, task: task.id })));
}

export async function generateMetadata(props: { params: Promise<{ run: string; task: string }> }) {
  const params = await props.params;
  const task = loadSnapshot(params.run)?.snapshot.tasks.find((t) => t.id === params.task);
  return { title: task ? `${task.title} · Replay · MPM Build` : "Replay · MPM Build" };
}

export default async function BenchmarkTaskPage(props: { params: Promise<{ run: string; task: string }> }) {
  const params = await props.params;
  const loaded = loadSnapshot(params.run);
  const index = loaded?.snapshot.tasks.findIndex((t) => t.id === params.task) ?? -1;
  if (!loaded || index < 0) notFound();
  const { snapshot, verified } = loaded;
  const task = snapshot.tasks[index];
  const label = taskLabel(task);
  const neighbour = (offset: number) => {
    const other = snapshot.tasks[index + offset];
    return other ? { href: `/benchmarks/${snapshot.id}/${other.id}`, label: taskLabel(other).key ?? other.title } : null;
  };

  return (
    <BenchShell
      wide
      crumbs={[
        { label: "Benchmarks", href: "/benchmarks" },
        { label: snapshot.name, href: `/benchmarks/${snapshot.id}` },
        { label: label.key ?? "Task" },
      ]}
    >
      <ReplayView
        task={task}
        verified={verified}
        recordedAt={snapshot.recordedAt}
        position={`${index + 1} of ${snapshot.tasks.length}`}
        prev={neighbour(-1)}
        next={neighbour(1)}
      />
    </BenchShell>
  );
}
