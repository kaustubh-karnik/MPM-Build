/**
 * Reads benchmark snapshots from disk. Server only (Node fs and crypto): pages call it at build time,
 * so the snapshots are baked into the build and the pages need neither the API nor a login.
 *
 * turbopackIgnore: without it the bundler copies the whole source tree into the production server.
 *
 * Folder: BENCHMARKS_DIR, or `benchmarks/` next to package.json.
 */
import { createHash } from "crypto";
import { readFileSync, readdirSync } from "fs";
import path from "path";

import { LoadedSnapshot, Snapshot, canonicalJson } from "@/lib/benchmarks";

const SCHEMA = "mpm-benchmark/1";

function benchmarksDir(): string {
  return process.env.BENCHMARKS_DIR || path.join(/* turbopackIgnore: true */ process.cwd(), "benchmarks");
}

function verify(snapshot: Snapshot): boolean {
  const { digest, ...body } = snapshot;
  return createHash("sha256").update(canonicalJson(body), "utf8").digest("hex") === digest;
}

export function loadSnapshots(): LoadedSnapshot[] {
  let files: string[];
  try {
    files = readdirSync(benchmarksDir()).filter((f) => f.endsWith(".json"));
  } catch {
    return [];
  }
  const out: LoadedSnapshot[] = [];
  for (const file of files) {
    try {
      const snapshot = JSON.parse(readFileSync(path.join(/* turbopackIgnore: true */ benchmarksDir(), file), "utf8")) as Snapshot;
      if (snapshot.schema !== SCHEMA || !snapshot.id || !Array.isArray(snapshot.tasks)) continue;
      out.push({ snapshot, file, verified: verify(snapshot) });
    } catch {
      // Not a snapshot (or not valid JSON): skip it rather than break the build.
    }
  }
  return out.sort((a, b) => b.snapshot.recordedAt.localeCompare(a.snapshot.recordedAt));
}

export function loadSnapshot(id: string): LoadedSnapshot | null {
  return loadSnapshots().find((s) => s.snapshot.id === id) ?? null;
}
