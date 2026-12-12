# Benchmark snapshots

Each `*.json` file here is a recorded run shown at `/benchmarks`. The web app reads them at build time, so the pages need no API, no login and no model calls.

A snapshot is exported from MPM's database after real task runs. It never comes from typed-in numbers. It holds:
- per task, the verdict, the test runs before and after, the recovery rounds, usage, the final diff and the event log;
- a SHA-256 digest of the content, which the page checks: an edited file shows **Digest mismatch**.

## Make one

1. Run the tasks in MPM (project → Tasks) and wait until they finish.
2. Export them:
   ```bash
   make benchmark-list
   make benchmark-export PROJECT=shopstack NAME="ShopStack incidents" SINCE=2026-12-12
   ```
3. Rebuild the web app with `make up` and open http://localhost:3000/benchmarks.

Without Docker: `cd backend && .venv/Scripts/python -m app.benchmarks export --project shopstack --name "..." --out ../frontend/nextjs/benchmarks/shopstack.json`.

Exports are redacted for token-shaped secrets (API keys, GitHub tokens, private keys). Review a file before you commit or share it: it contains the repo's code as the agent saw it.
