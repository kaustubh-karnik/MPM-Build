# MPM web

The Next.js 16 UI for MPM: login and first-run setup, projects, the agent workspace (chat, changes, files, terminal, tests), tasks, pull requests, and settings for models and integrations.

The browser only talks to this server. It proxies `/api/*`, `/healthz` and `/readyz` to the backend (see `next.config.mjs`), which keeps the login cookie first-party.

## Run

From the repository root, `make up` starts everything in Docker. For local development:

```bash
make run-backend      # FastAPI on :8000 (SQLite, no Redis needed)
make run-frontend     # this app on :3000
```

`BACKEND_INTERNAL_URL` (or `NEXT_PUBLIC_BACKEND_BASE_URL`, as in `.env.local`) sets where the backend is. The default is `http://127.0.0.1:8000`.

## Layout

- `src/app/`: pages: landing, `login`, `setup`, `projects`, `projects/[id]` (the workspace), `settings/{models,integrations,system}`.
- `src/components/agent/`: workspace panels (chat, code, diff, tasks, delivery, project settings).
- `src/components/llm/`: provider wizard and cards, roles editor, playground.
- `src/lib/`: API clients and types (`agent.ts`, `llm.ts`, `auth.ts`), plus the event reducer that turns the session's SSE stream into the timeline.

## Checks

```bash
npm run typecheck && npm run lint && npm run build
```

See the repository [README](../../README.md) and [ARCHITECTURE.md](../../ARCHITECTURE.md) for the whole system.
