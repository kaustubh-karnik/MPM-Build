# MPM Build

A self-hosted coding agent. Connect any LLM and point MPM at your repositories, then work with it in either of two ways:
- **Chat sessions**, the way you would with Cursor or Claude Code: the agent reads code, edits it, runs your tests in a sandbox and shows you the diff.
- **Tasks**: hand it a description, GitHub issues or Jira tickets. It works through them on its own, checks the result against your test suite, and turns the work into pull requests when you say so.

What sets it apart:
- **Any model:** OpenAI, Anthropic, Gemini, Groq, OpenRouter, Azure, Ollama, LM Studio and other OpenAI-compatible servers, with fallbacks.
- **Safe by default:** every session has its own git worktree and sandbox container. Your checkout is never touched. Risky commands ask first, and every push needs your click.
- **Verified:** task mode runs the tests before and after the change and only calls it done when nothing new broke.
- **Reviewable:** diffs, checkpoints and rewind; pull requests with the evidence in the description; review comments handed back to the agent in one click.

**Stack:** FastAPI, SQLAlchemy and Alembic, arq/Redis, PostgreSQL (SQLite for local dev), Next.js 14, Docker.

## Quick start (Docker)

```bash
make env       # creates .env with a generated Postgres password and master key (or: python3 scripts/make_env.py)
make up        # builds the sandbox image, then docker compose up -d --build
# open http://localhost:3000 → create the admin account → Settings → Models: connect an LLM → Projects
```

Before `make up`, set `MPM_HOST_PROJECTS_DIR` in `.env` to the folder that holds your repositories. It must be an **absolute** path (`make env` converts it), because sandbox containers mount it at the same path. Inside MPM it appears at `/projects`. On Linux it must be writable by UID 1000.

| Service | What it is |
|---|---|
| `web` | Next.js UI on port 3000; proxies `/api/*` to the API. |
| `api` | FastAPI on port 8000 (localhost only); runs database migrations on start. |
| `worker` | arq worker that runs agent sessions. |
| `postgres`, `redis` | State and job queue. |
| `socket-proxy` | Restricted Docker API (containers and exec only) that the api and worker use to start sandboxes; the sandbox can't reach it. |
| `sandbox-image` *(build profile)* | Builds `mpm-sandbox:latest` (Python, uv, pytest, Node, Go, ripgrep; non-root user). |
| `ollama` *(profile)* | Local LLMs: `docker compose --profile ollama up -d`. |
| `caddy` *(profile)* | HTTPS for a cloud VM: set `MPM_DOMAIN` and `MPM_COOKIE_SECURE=true`, then `--profile caddy`. |

## Using MPM

### Models (Settings → Models)
- **Providers.** OpenAI, Anthropic, Gemini, Groq, Cerebras, OpenRouter, Mistral, DeepSeek, xAI, Together, Fireworks or Azure OpenAI. Local options: Ollama (on the host or the `ollama` profile), LM Studio, vLLM, or any OpenAI-compatible URL. From Docker, reach the host with `host.docker.internal` (the presets do this). Raise Ollama's context with `OLLAMA_CONTEXT_LENGTH`; the default 2–4K tokens is too small for agent work.
- **Test and Probe.** *Test* lists the models and pings one. *Probe* checks streaming and tool calling. Models without tool calling use a text tool protocol automatically.
- **Roles.** The **Main** role runs the agent. The **Fast** role does cheap jobs: summaries, commit messages, memory suggestions, the explore subagent. Each role is a fallback chain: MPM retries transient errors, then moves to the next model.
- **Cost.** Set per-model prices to see cost under Settings → System & usage.

### Projects and chat sessions (Projects page)
- **Add a project.** Pick a folder under `/projects`, or clone a git URL (private GitHub repos work once GitHub is connected). MPM detects the languages and the test command.
- **Sessions.** Each session works in its own git worktree on a branch `mpm/<slug>-<id>`. The workspace shows:
  - the chat, with tool cards and live command output;
  - Changes (per-file diff with hunk revert), Files, Terminal and Tests;
  - a checkpoint menu to rewind the code, the conversation or both.
- **Modes:**

  | Mode | What the agent may do without asking |
  |---|---|
  | Plan | Read only. |
  | Review (default) | Edit freely in the worktree. Commands ask, unless they run the project's tests or are allowlisted. |
  | Auto | Edit and run commands. |
  | Full auto | Like Auto. |

  In every mode, dangerous commands (`rm -rf /`, `git push --force`, `curl … | sh`…) ask, and pushing and pull requests happen only when you click. *Always allow* on an approval card adds a project rule.
- **Project settings.** Test and setup commands, sandbox image, network on or off, extra environment variables (secret-looking names are rejected), permission rules, extra instructions, and memory options. Instruction files in the repo (`AGENTS.md`, `MPM.md`, `CLAUDE.md`, `.cursorrules`) are loaded automatically.
- **Project memory.** After a session, MPM may suggest lessons worth keeping, such as a setup step, a convention or a gotcha. The agent can also propose one with its `remember` tool. Nothing is saved until you accept the card. Accepted lessons go into `.mpm/MEMORY.md` on the session's branch, so they ship with the commit, and every new session reads them.
- **Long sessions.** Old tool outputs are cleared from the model's context first (they are saved, and the agent can read them back), then older turns are summarised. The header shows context use and the prompt-cache hit rate.

### GitHub, Jira and tasks
- **Connect** under Settings → Integrations:
  - GitHub with a fine-grained personal access token (Contents, Pull requests and Issues: read and write);
  - optionally Jira (Cloud: email + API token; Server/Data Center: personal access token).

  Tokens are stored encrypted and never reach the agent or the sandbox.
- **Create PR.** In a session, *Create PR* shows what will be pushed and a description MPM drafts: summary, files, test evidence and the verification verdict. Edit it and click. MPM commits, pushes the session branch (never forced) and opens the pull request. Later clicks push updates to the same PR.
- **Review follow-up.** *PR #n* lists the review comments. Tick the ones to address and the agent works on them on the same branch; you push the result.
- **Tasks** (the project's *Tasks* tab). Describe a task, or pick GitHub issues or Jira tickets, several at once. Each runs as its own session on a fresh branch from the latest base, one at a time per project:
  1. MPM runs the tests first (the baseline).
  2. The agent works, in Auto mode unless you pick another.
  3. MPM runs the tests again.

  If something that passed now fails, the evidence goes back to the agent, for up to two rounds. The session shows the verdict; publishing is still your click.

## Configuration (`.env`)

`.env` holds bootstrap values only; everything else is configured in the UI. See [.env.example](.env.example).

| Variable | Purpose |
|---|---|
| `MPM_POSTGRES_PASSWORD` | Password for the bundled Postgres (required). |
| `MPM_MASTER_KEY` | Encrypts stored secrets. Generated into the data volume if empty; back it up with the database. |
| `MPM_HOST_PROJECTS_DIR` | Host folder with your repositories (absolute path). |
| `MPM_SANDBOX_DRIVER`, `MPM_SANDBOX_IMAGE`, `MPM_SANDBOX_CPUS`, `MPM_SANDBOX_MEMORY_MB` | Where and how agent commands run. |
| `MPM_MEMORY_REFLECTION` | Memory suggestions after sessions (default on). |
| `MPM_PUBLIC_URL` | Address of this MPM, used for links in pull requests. |
| `MPM_WEB_PORT`, `MPM_WEB_BIND`, `MPM_API_PORT`, `MPM_API_BIND` | Ports and bind addresses (localhost by default). |
| `MPM_DOMAIN`, `MPM_COOKIE_SECURE` | HTTPS with the `caddy` profile. |
| `MPM_DATABASE_URL`, `MPM_REDIS_URL` | Local development without Docker. |

## Security model, in short

- **Login.** Always required; the first visit creates the admin account.
- **Secrets** (LLM keys, GitHub and Jira tokens) are encrypted with `MPM_MASTER_KEY`. The API never returns them, and they never appear in the sandbox's environment or in a prompt.
- **The sandbox.** Each session's container runs as UID 1000 with all capabilities dropped, CPU and memory limits, and optional network. It sees **only its own worktree** (read-write) and the repository's `.git` (read-only): not your checkout, your other repos, or other sessions.
- **Git.** Commits go through the agent's `git_commit` tool. It runs in the worker with hooks and `core.fsmonitor` disabled, using a git dir the worker recorded itself.
- **Without Docker** (`make run-backend`), commands run as local subprocesses without isolation (`MPM_SANDBOX_DRIVER=local`); the UI warns about this.
- **Health checks:** `GET /healthz` (process up), `GET /readyz` (database and Redis reachable), `GET /api/system/status` (signed in; includes the worker heartbeat).

## Development

```bash
make install-all      # backend/.venv + frontend node_modules
make run-backend      # FastAPI on :8000 (SQLite in ./.mpm-data, no Redis)
make run-frontend     # Next.js on :3000
make test             # backend tests
make lint             # ruff + tsc + eslint
make eval             # agent evals with a scripted model, checked against backend/evals/baseline.json
make eval MODEL=openai:<model> KEY=OPENAI_API_KEY RUNS=3   # ... with a real model
```

CI (`.github/workflows/ci.yml`) runs:
- backend lint and tests, and the scripted evals;
- the frontend type-check, lint and build;
- the Docker image builds and a compose smoke test, including a check that a sandbox sees only its own worktree.

### Repository layout

```
backend/
  app/            FastAPI app: agent/ (loop, tools, sandbox, git, tasks, delivery), llm/ (gateway),
                  integrations/ (GitHub, Jira), api/, auth/, core/, db/, retrieval/ (repo profile, symbol graph)
  migrations/     Alembic migrations
  tests/          unit and end-to-end tests (scripted model, real git, fixture repos)
  evals/          agent evals and their baseline
frontend/nextjs/  the web UI
docker/           Dockerfiles for api, web and the sandbox; Caddyfile
docs/             design documents
scripts/          make_env.py
```

### Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md): components, data model, how a session runs, permissions, the LLM gateway, security boundaries.
- [docs/agent-context-and-memory.md](docs/agent-context-and-memory.md): prompt layout, context tiers, repository memory, repo map, explore subagent, evals.
- [docs/delivery-and-tasks.md](docs/delivery-and-tasks.md): integrations, publishing, review follow-up, task mode, the verification gate, the queue.

## History

MPM started as v0.1, a LangGraph pipeline that turned Jira tickets into patches through a fixed chain of agents, driven by a single dashboard. It was rebuilt in phases into the agent described here:
- **Phase 0:** stack, login, secrets, worker.
- **Phase 1:** LLM gateway.
- **Phase 2:** agent workspace.
- **Part A:** sandbox isolation.
- **Phase 2.5:** context and memory.
- **Phase 3:** GitHub delivery and task mode.

The v0.1 code was removed once task mode covered it. Its repository profiler and symbol graph live on in `backend/app/retrieval`. The rest is in the git history.
