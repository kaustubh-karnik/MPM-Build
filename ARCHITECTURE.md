# MPM Build: architecture

MPM is a self-hosted coding agent. A FastAPI backend runs the agent and stores state. A worker executes agent runs. Commands run in per-session sandbox containers. A Next.js app is the only thing the browser talks to.

This document is the map: the components, how a run flows through them, and where each concern lives in the code. Two topic documents go deeper:
- [docs/agent-context-and-memory.md](docs/agent-context-and-memory.md): prompt layout, context tiers, repository memory, the repo map, the explore subagent and evals.
- [docs/delivery-and-tasks.md](docs/delivery-and-tasks.md): GitHub and Jira integrations, publishing, review follow-up, task mode, the verification gate and the queue.

## 1. Components

```
browser ──► web (Next.js :3000) ──/api/*──► api (FastAPI :8000) ──► postgres
                                               │  ▲                   redis (arq queue)
                                               │  └── SSE events ◄────┐
                                               ▼                      │
                                        worker (arq) ── agent loop ───┘
                                               │
                          docker-gate ◄────────┤ (only what sandboxes need)
                               │               └──► LLM providers, GitHub, Jira (HTTPS)
                               ▼
                    sandbox container per session
                    (own worktree rw, repo .git ro)
```

| Service (`docker-compose.yml`) | Role |
|---|---|
| `web` | Next.js 14 UI. Proxies `/api/*`, `/healthz` and `/readyz` to the API, so the login cookie stays first-party and one port is enough. |
| `api` | FastAPI. REST and SSE endpoints; runs Alembic migrations on start. Listens on localhost only by default. |
| `worker` | arq worker that runs agent sessions (`run_agent_session`) and, next to them, writes a heartbeat, requeues lost jobs and runs the sandbox janitor. |
| `postgres`, `redis` | State, and the job queue. Without Redis (local dev), runs happen as asyncio tasks inside the API. |
| `docker-gate` | The only service with the Docker socket (`app/dockergate`). The api and worker start sandboxes through it; the sandbox can't reach it. |
| `egress-proxy` | Internet access for sandboxes limited to package sites (`app/egress`). Reached through a Unix socket in a volume, not over a network. |
| `sandbox-image` (build profile) | Builds `mpm-sandbox:latest`: Python, uv, pytest, Node, Go, ripgrep; non-root user. |
| `ollama`, `caddy` (profiles) | Local models; HTTPS for a cloud VM. |

Local development without Docker: SQLite in `./.mpm-data`, no Redis, and commands run as local subprocesses (`MPM_SANDBOX_DRIVER=local`, shown as a warning in the UI). MPM refuses to run commands that way when other people can reach it, unless `MPM_ALLOW_UNSANDBOXED=true`.

## 2. Backend layout (`backend/app`)

| Package | What it holds |
|---|---|
| `main.py`, `worker.py` | App factory (routers, CORS, migrations, recovery of interrupted runs) and the arq worker. |
| `core/` | `settings.py` (all `MPM_*` settings), `secrets.py` (Fernet encryption with the master key), `secret_store.py` (encrypted secrets in the DB), `security.py` (password hashing, tokens). |
| `db/` | SQLAlchemy models and sessions. Migrations live in `backend/migrations/versions` (0001–0005). |
| `auth/` | First-run admin setup, login sessions (HTTP-only cookie), personal API tokens (Bearer), and the `require_user` / `require_admin` dependencies. |
| `llm/` | The gateway: provider presets, adapters (`openai_compat`, `anthropic`), role chains with fallback, retries, usage and cost, probes, URL safety checks (`net.py`). |
| `agent/` | The agent: loop, tools, prompts, context management, memory, sandbox, git, sessions, permissions, tasks, verification, delivery. |
| `integrations/` | GitHub and Jira REST clients, and where their config and tokens are stored. |
| `egress/` | The restricted network: `policy.py` (allowed hosts, address and TLS checks), `proxy.py` (its own service) and `relay.py` (one container per sandbox). |
| `dockergate/` | The Docker gate: `policy.py` (what is allowed, rebuilt field by field) and `main.py` (forwards it). Runs as its own service. |
| `retrieval/` | Repository profiling (languages, frameworks, test runners) and the symbol graph behind `find_relevant_files`. |
| `api/` | HTTP routers: `auth`, `health`, `llm`, `projects`, `sessions`, `integrations`, `delivery`. |

### Data model

| Table | Holds |
|---|---|
| `users`, `auth_sessions`, `api_tokens` | Accounts and logins. |
| `stored_secrets` | Encrypted API keys and integration tokens. |
| `llm_providers`, `llm_models`, `llm_role_assignments`, `llm_usage` | Connected models, the Main/Fast role chains, per-call usage and cost. |
| `projects` | A repository: path, remote, base branch, default mode, settings (test/setup command, sandbox image, network and allowed sites, env, permission rules, instructions, memory options) and a detected profile. |
| `agent_sessions` | A chat or task session: worktree, branch, base commit, mode, model, status, todos, token and cost totals, budget, `context` (repo map, instructions, memory), `task` (task mode state) and `delivery` (pushed branch and PR). |
| `agent_messages` | The conversation the model sees, with masking and compaction flags. |
| `agent_events` | Append-only event log; the UI is built from it (SSE). |
| `approvals`, `checkpoints` | Pending permission requests, and snapshots for rewind. |
| `memory_suggestions` | Lessons proposed for the repo's memory file, waiting for approval. |
| `integrations`, `task_queue` | GitHub/Jira config; queued tasks per project. |

## 3. A session, end to end

1. **Create.** `POST /api/projects/{id}/sessions` creates a git worktree on a new branch `mpm/<slug>-<id6>` from the base branch (fetched from `origin` first for cloned projects). It snapshots the instructions, memory index and repo map into `context`, then saves the first user message.
2. **Dispatch.** `runner.dispatch` marks the session queued and either enqueues an arq job or starts an asyncio task. A job runs only if it can move the session from `queued` to `running`, so duplicate jobs are harmless. The worker uses that to queue sessions again that have waited over 2 minutes, in case Redis lost the job. On startup, runs left `running` are marked `interrupted`; the user can resume them.
3. **Run** (`loop.run_session` → `Agent.run`):
   - **Sandbox.** Ensure the sandbox: a Docker container with only this worktree mounted read-write and the repo's `.git` read-only. No capabilities, CPU and memory limits, network limited per project, no tokens in its environment. The project's setup command runs once per container: again if the container has to be recreated (deleted by hand, or replaced because the project's image, services, variables, network or setup command changed). Project services (`agent/services.py`) are containers that join the sandbox's network namespace, so tests reach them on localhost and other sessions can't; setup waits until they are healthy. An environment that can't start ends the run before the first model call, with the verdict `infra` for tasks. The worker's janitor stops a sandbox after `MPM_SANDBOX_IDLE_MINUTES` idle (it starts again on the next command) and removes sandboxes whose session was deleted.
   - **Task baseline.** For a task, run the test baseline.
   - **The loop.** Fit the context (mask old results at 55% of the window, summarise at 80%). Call the model through the gateway (streaming; native tool calls, or a text tool protocol for models without them). Check each tool call against the permissions and run it.
   - **Stopping.** When the model stops calling tools, a chat session goes `idle`. A task first goes through the verification gate. A pass is confirmed in a second, clean sandbox, and the changed tests are run against the original code to see whether they prove the fix. A reviewer with a fresh context then checks the change against the ticket; it can send the task back once but can't change the verdict. What the verdict is based on is kept as a downloadable evidence file. The gate may send the task back for up to two recovery rounds.
   - **Limits.** Budget and step limits pause the run with a message. Steps are model calls per run: 60 in chat and 200 in Task mode by default, or the project's `max_steps`. Queued tasks get a $5 budget unless the task or the project's `task_budget_usd` says otherwise (0 = no limit; only enforced for models with prices set).
4. **Events.** Everything the loop does is appended to `agent_events` and streamed over SSE (`GET /api/sessions/{id}/events`). The browser rebuilds the timeline, terminal, tests and usage from them. Main types:
   - `status`, `user.message`, `assistant.delta`, `reasoning.delta`, `assistant.message`, `usage`;
   - `tool.start`, `tool.output`, `tool.result`, `test.result`;
   - `approval.request`, `approval.decided`, `question`, `todo`;
   - `files.changed`, `checkpoint`, `checkpoint.saved`, `compaction`, `fallback`, `notice`, `error`;
   - `memory.suggested`, `memory.decided`, `subagent.*`, `task`, `delivery`.
5. **Checkpoints.** After a run, changes are snapshotted as a checkpoint, which the user can rewind to (code, conversation or both).
6. **Reflection.** When a session goes idle after real work, the Fast model may propose memory suggestions (see the context doc).

### Tools

| Tool | Risk | Notes |
|---|---|---|
| `list_dir`, `glob`, `grep`, `read_file` | read | Windowed reads, capped grep. |
| `edit_file`, `multi_edit`, `write_file`, `delete_file` | write | Worktree only; syntax check after edits. |
| `run_command`, `run_tests` | exec | In the sandbox; test output is parsed into pass/fail counts. |
| `git_status`, `git_diff`, `git_log`, `git_commit` | read / write | Git runs in the worker with hooks and `core.fsmonitor` disabled and a recorded git dir. |
| `find_relevant_files`, `repo_map`, `explore` | read | Ranking from the symbol graph; personalized repo map; read-only subagent. |
| `todo_write`, `ask_user`, `read_output`, `notes`, `remember` | none | Plan, questions, offloaded outputs, session notes, memory suggestions. |

### Permissions (`agent/permissions.py`)

| Mode | Write | Exec | Publish |
|---|---|---|---|
| Plan | denied | denied | ask |
| Review (default) | allowed | ask, unless the project's tests or an allowlisted command | ask |
| Auto / Full auto | allowed | allowed | ask |

- **Read tools** are always allowed.
- **Project deny rules** override everything.
- **Dangerous commands** (`rm -rf /`, `git push`, force operations, `curl | sh`, `sudo`…) ask in every mode unless a project rule allows them.
- **Publishing always asks.** Pushing and pull requests are never automatic; they're a button in the UI.

## 4. LLM gateway (`backend/app/llm`)

- **Roles.** `main` (the agent), `fast` (summaries, commit messages, reflection, explore) and `reviewer` (checks finished tasks). Each is an ordered chain of models; `fast` falls back to the `main` chain, and `reviewer` to the task's own model, then to `main`.
- **Retries and fallback.** Transient errors (rate limit, timeout, connection, 5xx) are retried with backoff, then the next model in the chain is tried. A "context length exceeded" error triggers compaction and one retry.
- **Adapters.** OpenAI-compatible (OpenAI, Azure, Gemini, Groq, Cerebras, OpenRouter, Mistral, DeepSeek, xAI, Together, Fireworks, Ollama, LM Studio, vLLM…) and Anthropic, with prompt caching.
- **Reasoning models.** Each model has a reasoning effort (sent as `reasoning_effort`; unset = provider default) and a carry-over setting. With carry-over on, the model's reasoning is stored with its message (`agent_messages.reasoning`) and sent back as `reasoning_content` on later calls, so thinking models (DeepSeek, GLM, Qwen on vLLM) keep their train of thought between tool calls. Auto is on for OpenAI-compatible servers and off for OpenAI itself, Azure and Anthropic. Carried reasoning is capped at 16,000 characters per message (keeping the end), deterministically, so the prompt cache keeps working.
- **Usage and cost.** Usage is normalized: input includes cached tokens, cache reads cost 0.1× and cache writes 1.25×. Every call is recorded in `llm_usage`.
- **URL checks.** Provider and integration URLs pass through `net.py`, which always refuses cloud metadata endpoints (such as 169.254.169.254).

## 5. Security boundaries

- **Login.** Login is always required; the first visit creates the admin account, with the setup code from the install (`MPM_SETUP_TOKEN`). Failed sign-ins are counted in Redis: 10 per address and account, 50 per account, in 15 minutes (`auth/limits.py`). An address comes from `X-Forwarded-For` only if one of our own proxies sent it (`auth/client_address.py`). Admin-only actions: projects, integrations, providers.
- **Secrets.** Stored encrypted with `MPM_MASTER_KEY` (generated into the data volume if unset), never returned by the API (only hints), never put in the sandbox environment or the prompt.
- **Sandbox isolation.** A sandbox sees only its own worktree and the repo's git metadata (read-only). Git that writes runs in the worker, hardened against planted hooks and config.
- **Docker.** Whoever controls the Docker API controls the machine, so only `docker-gate` has the socket. It knows the requests MPM makes and refuses all others. Each request is rebuilt from checked values, never passed through. It refuses privileged mode, extra capabilities, host namespaces and networks, commands as root, and mounts other than one worktree and one read-only git folder. Containers are looked up first and then addressed by full id, and only those labelled as this install's sandboxes are visible. Two installs on one machine need different `COMPOSE_PROJECT_NAME`s, which also separates their volumes and networks. One limit: Docker follows symlinks in the projects folder when a container starts. The gate refuses paths with a symlink on create and again just before start, which leaves a window of milliseconds; a container that won that race would get a read-only view as an ordinary user without capabilities.
- **Internet access.** With a project's network set to `packages` (the default for new projects), the sandbox has no network interface. A relay container in its network namespace listens on localhost and forwards to the `egress-proxy` service over a Unix socket that the sandbox can't see. The relay, not the sandbox, says which session and which extra hosts apply. The proxy accepts `CONNECT` to allowed host names only. It resolves the name itself, connects only to public addresses, and compares the name in the TLS handshake (SNI) with the allowed one, because registries share CDN addresses with other sites. Blocked requests are printed by the relay and added to the command's output. Remaining risks: registries that accept uploads, and `network: on`, which is the open internet and the local network.
- **Git credentials.** The GitHub token reaches git through per-process environment config scoped to the connected host: not argv, not the remote URL, not a file. Pushes are never forced.
- **Text from outside.** Ticket and issue text is marked as written by other people. Memory suggestions are screened for secrets and instruction-like text, and are only saved after approval.

## 6. Frontend (`frontend/nextjs/src`)

| Path | What it is |
|---|---|
| `app/page.tsx` | Landing page. |
| `app/setup`, `app/login` | First-run admin setup and login. |
| `app/projects/page.tsx` | Projects list; add a local folder or clone a URL. |
| `app/projects/[id]/page.tsx` | The workspace. Left: sessions and files. Center: Changes, File, Terminal, Tests. Right: chat. Plus the start screen with *New session* and *Tasks*. |
| `app/settings/{models,integrations,system}` | LLM providers and roles; GitHub and Jira; health and usage. |
| `components/agent/*` | `ChatPanel` (timeline, approvals, memory cards), `CodePanel` (tree, viewer, changes, terminal, tests), `DiffView`, `ProjectSettingsPanel`, `TasksPanel`, `DeliveryPanel` (task card, publish and review drawer). |
| `components/llm/*` | Provider wizard and cards, roles editor, playground. |
| `lib/agent.ts`, `lib/llm.ts`, `lib/auth.ts` | API clients and types; the SSE subscription; the event reducer that builds the timeline. |

## 7. Tests, evals and CI

- **`backend/tests`.** Unit and end-to-end tests. The end-to-end tests drive the real API and agent loop with a scripted fake model, real git and real test runs on fixture repos (`py_shop`, `node_cart`). GitHub and Jira are mocked at the HTTP layer.
- **`backend/evals`.** Five fixture tasks run through the real loop. They report success, model calls, tokens, cache reads, cost and compactions; `--check` fails on regressions against `baseline.json`.
- **CI** (`.github/workflows/ci.yml`). Backend lint and tests, scripted evals, frontend type-check, lint and build, Docker image builds, a compose smoke test, and a real-Docker sandbox isolation check.

## 8. History

MPM began as v0.1: a LangGraph pipeline that took Jira tickets through a fixed chain of agents (analyze, retrieve, generate fix, validate patch, apply, sandbox test, recover), driven by a single dashboard. The rebuild replaced it in phases:
- **Phase 0:** stack, login, secrets, worker.
- **Phase 1:** LLM gateway and settings UI.
- **Phase 2:** agent core and workspace.
- **Part A:** sandbox isolation.
- **Phase 2.5:** context and memory.
- **Phase 3:** GitHub delivery and task mode.

When task mode covered the v0.1 use case, the pipeline, its MCP clients, the legacy routes, `test_pipeline.py` and the dashboard were removed. Of its retrieval stack, the repository profiler and symbol graph were kept. Everything else is in the git history.
