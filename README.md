<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.png" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.png" />
  <img src="docs/assets/banner-light.png" alt="MPM Build: the self-hosted coding agent that proves its work" width="100%" />
</picture>

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://readme-typing-svg.demolab.com/?font=JetBrains+Mono&size=22&duration=2600&pause=900&center=true&vCenter=true&width=720&height=44&lines=Bring+any+model%2C+with+fallbacks.;Give+every+session+its+own+sandbox.;Run+the+tests+before+and+after.;Let+the+tests+decide%2C+not+the+model.;Open+the+PR+when+you+say+so.&color=F97316" />
  <img src="https://readme-typing-svg.demolab.com/?font=JetBrains+Mono&size=22&duration=2600&pause=900&center=true&vCenter=true&width=720&height=44&lines=Bring+any+model%2C+with+fallbacks.;Give+every+session+its+own+sandbox.;Run+the+tests+before+and+after.;Let+the+tests+decide%2C+not+the+model.;Open+the+PR+when+you+say+so.&color=C2410C" alt="Bring any model. Give every session its own sandbox. Run the tests before and after." />
</picture>

A self-hosted coding agent. Connect any LLM, point it at your repositories, and either **pair with it in a chat** or **hand it tasks** (a description, GitHub issues, Jira tickets). Every task is checked against your own test suite before it's called done.

<a href="#-benchmarks"><img src="https://img.shields.io/badge/%E2%96%B6%20Benchmarks-C2410C?style=for-the-badge&labelColor=0D0D0D" alt="Benchmarks" /></a> <a href="ARCHITECTURE.md"><img src="https://img.shields.io/badge/Architecture-0891B2?style=for-the-badge" alt="Architecture" /></a> <a href="docs/agent-context-and-memory.md"><img src="https://img.shields.io/badge/Context%20%26%20memory-6366F1?style=for-the-badge" alt="Context and memory" /></a> <a href="docs/delivery-and-tasks.md"><img src="https://img.shields.io/badge/Tasks%20%26%20delivery-059669?style=for-the-badge" alt="Tasks and delivery" /></a>

<a href="https://github.com/kaustubh-karnik/MPM-Build/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/kaustubh-karnik/MPM-Build/ci.yml?branch=main&style=for-the-badge&label=CI&labelColor=0D0D0D&color=059669" alt="CI" /></a> <img src="https://img.shields.io/badge/python-3.12-D97706?style=for-the-badge&labelColor=0D0D0D" alt="Python 3.12" /> <img src="https://img.shields.io/badge/self--hosted-docker%20compose-0891B2?style=for-the-badge&labelColor=0D0D0D" alt="Self-hosted with Docker Compose" /> <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-525252?style=for-the-badge&labelColor=0D0D0D" alt="License: Apache 2.0" /></a> <a href="https://github.com/kaustubh-karnik/MPM-Build/commits/main"><img src="https://img.shields.io/github/last-commit/kaustubh-karnik/MPM-Build?style=for-the-badge&labelColor=0D0D0D&color=6366F1" alt="Last commit" /></a>

<br />
<br />

<img src="docs/assets/demo.gif" alt="Replaying a recorded MPM task: the agent investigates INC-004, fixes the tax calculation, and the verification gate marks it Verified" width="860" />

<sub>A recorded task replayed at 16×: <b>INC-004</b> from the ShopStack benchmark, fixed by DeepSeek V4.1 Flash for $0.017.</sub>

</div>

---

## 📑 Contents

- [Why MPM](#-why-mpm)
- [Screenshots](#-screenshots)
- [Benchmarks](#-benchmarks)
- [How it works](#-how-it-works)
- [Tech stack](#-tech-stack)
- [Quick start](#-quick-start)
- [Using MPM](#-using-mpm)
- [Configuration](#-configuration)
- [Security model](#-security-model)
- [Project structure](#-project-structure)
- [Development](#-development)
- [Roadmap](#-roadmap)
- [Contributing](#-contributing)
- [License](#-license)
- [History](#-history)

---

## ✨ Why MPM

<table>
<tr>
<td width="50%" valign="top">

### ✅ Verified, not trusted
- Task mode runs your tests **before** the agent starts and **after** it stops
- The verdict comes from comparing the two runs, **never from the model's claim**
- A test that passed and now fails, or tests that **stop running**, send the evidence back for up to two recovery rounds
- A pass is confirmed in a **second, clean sandbox**, so an undeclared dependency can't slip through
- The changed tests also run on the **original code**: if none fails there, the fix is marked **not proven**
- A **reviewer with a fresh context** checks the diff against the ticket. It can send the task back once, but never overrules the tests
- An **evidence file** records every test run, the environment and the review, tied to the exact code that was tested
- Risky lines (secrets, disabled certificate or access checks, CI edits) and weakened tests are flagged for review

</td>
<td width="50%" valign="top">

### 🛡️ Sandboxed by default
- Every session gets its own **git worktree** and **sandbox container**; your checkout is never touched
- The container runs as a non-root user with all capabilities dropped, and sees **only its own worktree**
- Secrets never reach the sandbox or a prompt
- New projects can reach **package sites only**, so a bad dependency can't send your code elsewhere
- Tests that need Postgres, Redis or another service get their own, [next to the sandbox](docs/environments.md)
- Risky commands ask first, and **every push is your click**

</td>
</tr>
<tr>
<td width="50%" valign="top">

### 🧠 Any model
- OpenAI, Anthropic, Gemini, OpenRouter, Groq, Cerebras, Mistral, DeepSeek, xAI, Azure…
- Local: **Ollama**, LM Studio, vLLM or any OpenAI-compatible URL
- **Main**, **Fast** and **Reviewer** roles, each a fallback chain with retries
- Models without tool calling get a text tool protocol automatically; per-model prices give live cost

</td>
<td width="50%" valign="top">

### 🔀 Reviewable delivery
- Per-file diffs with **hunk revert**, checkpoints and **rewind** (code, conversation or both)
- **Create PR** pushes the branch (never forced) with a description that carries the test evidence
- **Review follow-up:** tick PR comments and the agent addresses them on the same branch
- Tasks from a description, **GitHub issues** or **Jira tickets**, queued per project

</td>
</tr>
<tr>
<td width="50%" valign="top">

### 🧩 Context that lasts
- Old tool output is cleared first, then older turns are summarised, so long sessions keep going
- A **repo map** and symbol graph point the agent at the right files; an **explore subagent** reads on its behalf
- `AGENTS.md`, `CLAUDE.md`, `.cursorrules` and `MPM.md` are loaded automatically
- **Project memory:** lessons you approve go to `.mpm/MEMORY.md` and ship with the commit

</td>
<td width="50%" valign="top">

### 📼 Benchmarks you can replay
- Export any run to a **snapshot**: verdicts, before and after tests, usage, cost and the final diff
- `/benchmarks` replays each session step by step from its event log, **without calling a model**
- A SHA-256 digest is re-checked in the browser, so an edited snapshot shows as such
- Needs no login, so it works as a demo

</td>
</tr>
</table>

---

## 📸 Screenshots

<img src="docs/assets/workspace.png" alt="The MPM workspace: sessions, the diff of a task, the test results, and the task card marked Verified" />
<p align="center"><sub><b>The workspace</b>: sessions on the left, the diff with per-hunk revert in the middle, the test run below it, and the task's verdict, todos and memory suggestions on the right</sub></p>

<table>
<tr>
<td width="50%" valign="top">
<img src="docs/assets/tasks.png" alt="The Tasks tab: describe a task or pick GitHub issues or Jira tickets" />
<p align="center"><sub><b>Tasks</b>: describe it, or pick GitHub issues or Jira tickets; each runs on a fresh branch</sub></p>
</td>
<td width="50%" valign="top">
<img src="docs/assets/benchmark-run.png" alt="A recorded benchmark run: provenance, digest, stats and the task table" />
<p align="center"><sub><b>A recorded run</b>: provenance, digest, totals, and every task's before and after tests</sub></p>
</td>
</tr>
</table>

---

## 📊 Benchmarks

**ShopStack incidents:** 9 production-style incidents in a Flask and Express monorepo, run as MPM tasks one after another. Each started on a fresh branch from the same base, where the repo's own suites gave **51 passed, 20 failed** (pytest and Jest together).

<table>
<tr>
<td align="center"><h3>9 / 9</h3><sub>verified by the tests</sub></td>
<td align="center"><h3>0</h3><sub>recovery rounds needed</sub></td>
<td align="center"><h3>$0.04</h3><sub>total model spend</sub></td>
<td align="center"><h3>193</h3><sub>model calls · 214 tool calls</sub></td>
<td align="center"><h3>1 h 26 m</h3><sub>active agent time</sub></td>
</tr>
</table>

| Incident | Service | Model | Tests after<br/><sub>(before: 51 ✓ 20 ✗)</sub> | Fixed | Cost | Time |
|---|---|---|:---:|:---:|---:|---:|
| `INC-001` 500 on login after a deploy | Python | DeepSeek V4.1 Flash | 53 ✓ 18 ✗ | 2 | $0.0069 | 2 m 30 s |
| `INC-004` payment flow failing in CI | Python | DeepSeek V4.1 Flash | 56 ✓ 15 ✗ | 5 | $0.0166 | 3 m 43 s |
| `INC-007` SQL injection in product search | Python | DeepSeek V4.1 Flash | 53 ✓ 18 ✗ | 2 | $0.0066 | 2 m 59 s |
| `INC-008` 500 on checkout | Python | DeepSeek V4.1 Flash | 52 ✓ 19 ✗ | 1 | $0.0068 | 2 m 50 s |
| `INC-101` unhandled rejection on `GET /users/:id` | Node | Gemini (free tier) | 52 ✓ 19 ✗ | 1 | free | 25 m 17 s |
| `INC-104` valid emails rejected at sign-up | Node | Gemini (free tier) | 54 ✓ 19 ✗ | 1 | free | 17 m 20 s |
| `INC-106` pagination skips the first page | Node | Gemini (free tier) | 58 ✓ 13 ✗ | 7 | free | 16 m 1 s |
| `INC-107` crash on users without a profile | Node | Gemini (free tier) | 59 ✓ 12 ✗ | 8 | free | 10 m 11 s |
| `INC-108` search fails: missing `fuse.js` | Node | Gemini (free tier) | 53 ✓ 18 ✗ | 2 | free | 5 m 40 s |

> [!NOTE]
> **How to read this.** Each incident fixes only its own bug, so the remaining failures belong to the other incidents. *Fixed* counts tests that failed in the baseline and pass after the change. INC-104 adds two tests of its own. The Node tasks ran on Gemini's free tier, which falls back between Gemini models under rate limits and doesn't report token counts while streaming. Times count active agent time; a session that was paused and resumed later doesn't count the wait. These runs were recorded before the clean-sandbox check and the reviewer existed, and haven't been repeated since.

> [!TIP]
> **The benchmark caught two bugs in MPM itself.** A dependency upgrade once broke three Jest files on import, so their failing tests *disappeared*, and the gate counted that as fixed. The gate now fails a run when fewer tests run than before. A hung test run also hit the 10-minute idle timeout of the Docker socket proxy MPM used then and errored the whole session. Commands now survive a dropped output stream, recover what they printed from a log, and time out normally.

Every row has a step-by-step replay, the final diff and the test output. Start MPM and open **`/benchmarks`**, or see [how snapshots are exported](frontend/nextjs/benchmarks/README.md).

---

## 🏗 How it works

```mermaid
flowchart LR
    you(["You, in the browser"]) --> web["web<br/>Next.js · :3000"]
    web -- "/api/*" --> api["api<br/>FastAPI · :8000"]
    api -. "SSE events" .-> web
    api --> pg[("PostgreSQL")]
    api --> redis[("Redis · arq")]
    redis --> worker["worker<br/>agent loop"]
    worker --> pg
    worker --> gw{{"LLM gateway<br/>role chains · fallback · cost"}}
    gw --> llms["OpenAI · Anthropic · Gemini<br/>OpenRouter · Ollama · …"]
    worker -- "only what sandboxes need" --> gate["docker-gate"]
    gate --> box[["sandbox per session<br/>own worktree rw · .git ro<br/>+ its test services"]]
    box -- "package sites only" --> egress["egress-proxy"]
    worker --> forge["GitHub · Jira"]
```

**A task, from ticket to pull request:**

```mermaid
flowchart TD
    A["Task: a description, a GitHub issue or a Jira ticket"] --> B["Fresh worktree and branch<br/>from the latest base"]
    B --> C["Baseline: run the project's tests"]
    C --> D["Agent loop: read · edit · run · test"]
    D --> E{"Verification gate<br/>before vs after"}
    E -- "fixed something, broke nothing" --> K{"Again in a clean sandbox"}
    K -- "passes" --> P["Do the new tests catch the bug<br/>on the original code?"]
    P --> R{"Reviewer: does it<br/>match the ticket?"}
    R -- "objects, once" --> G
    R -- "fine" --> F["✓ Verified, with an evidence file"]
    K -- "fails" --> G
    E -- "new failure · fewer tests ran · nothing fixed" --> G["Evidence goes back to the agent"]
    G -- "at most 2 recovery rounds" --> D
    E -- "tests can't run here" --> H["Infra: stop and say why"]
    F --> I["You review the diff, then click Create PR"]
```

**Highlights**

- 🔁 **Model-agnostic loop.** Streaming with native tool calls, or a text tool protocol for models without them. Gemini's thought signatures and other providers' reasoning are carried between turns.
- 🧪 **A deterministic gate.** The baseline is cached per base commit, command and environment. The verdict is computed from test counts and failing-test names, outside the model.
- 🧱 **Least privilege everywhere.** The api and worker reach Docker only through MPM's own gate, which checks every field of every request and only touches this install's sandboxes. The sandbox can't reach the gate. Git commits run in the worker with hooks disabled.
- 📡 **Everything is an event.** The loop appends to `agent_events`. The UI, the replay and the benchmark exporter are all built from that one log.

The [architecture guide](ARCHITECTURE.md) covers the data model, permissions, the gateway and every security boundary.

---

## 🧰 Tech stack

<p align="center">
  <img src="https://skillicons.dev/icons?i=py,fastapi,postgres,redis,docker,nextjs,react,ts,git,githubactions&theme=light" alt="Python, FastAPI, PostgreSQL, Redis, Docker, Next.js, React, TypeScript, Git, GitHub Actions" />
</p>

| Layer | Technology |
|---|---|
| **API** | FastAPI, SQLAlchemy 2, Alembic migrations, Pydantic |
| **Jobs** | arq on Redis; without Redis, runs are asyncio tasks inside the API |
| **Data** | PostgreSQL (SQLite for local development) |
| **LLM gateway** | httpx adapters (OpenAI-compatible and Anthropic), streaming, retries, fallback chains, usage and cost |
| **Sandbox** | Docker Engine API through a purpose-built gate; image with Python, uv, pytest, Node, Go and ripgrep |
| **Git** | Worktrees per session, checkpoints, `git` driven from the worker |
| **Web** | Next.js 16 (App Router), React 19, TypeScript, Server-Sent Events |
| **Integrations** | GitHub REST (fine-grained PAT), Jira Cloud and Data Center |
| **Security** | Fernet-encrypted secrets, HTTP-only session cookie, bearer API tokens |
| **CI** | GitHub Actions: lint and tests, scripted agent evals, frontend build, and a compose smoke test. Scans for leaked secrets and vulnerable dependencies. Tagged versions publish images for amd64 and arm64 |

---

## 🚀 Quick start

### Prerequisites

- **Docker** with Compose (Docker Desktop on macOS and Windows)
- **Python 3** to generate `.env`, and `make` (or run the commands from the [Makefile](Makefile) yourself)
- An **LLM**: an API key for any supported provider, or Ollama running locally

### Run it

```bash
make env       # creates .env with generated secrets and prints your setup code
make up        # builds the sandbox image, then docker compose up -d --build
```

Open **http://localhost:3000**, then:
1. Create the admin account, using the setup code that `make env` printed.
2. Under **Settings → Models**, connect a provider.
3. Under **Projects**, add a repository and start a session. 🎉

> [!IMPORTANT]
> Before `make up`, set `MPM_HOST_PROJECTS_DIR` in `.env` to the folder that holds your repositories. It must be an **absolute path**, because sandbox containers mount it at the same path. Inside MPM it appears as `/projects`. On Linux it must be writable by UID 1000.

<details>
<summary><b>Installing a released version without building</b></summary>

<br />

Each release from 0.2.0 on has ready-made images for amd64 and arm64. Get the files of that version, then use `make install` in place of `make up`:

```bash
git clone --branch v0.2.0 https://github.com/kaustubh-karnik/MPM-Build.git && cd MPM-Build
make env
make install   # downloads the images, then starts MPM
```

It needs Docker Compose 2.24 or newer. Without `make`, run `docker compose -f docker-compose.yml -f compose.release.yml up -d`, and pass both files whenever you run `up` again. See the [releases](https://github.com/kaustubh-karnik/MPM-Build/releases) for what is available.

</details>

<details>
<summary><b>What's running</b></summary>

<br />

| Service | What it is |
|---|---|
| `web` | Next.js UI on port 3000; proxies `/api/*` to the API |
| `api` | FastAPI on port 8000 (localhost only); runs database migrations on start |
| `worker` | arq worker that runs agent sessions |
| `postgres`, `redis` | State and the job queue |
| `egress-proxy` | Lets sandboxes reach package sites and nothing else |
| `docker-gate` | The only service that can reach Docker. Starts sandboxes and refuses everything else |
| `sandbox-image` *(build profile)* | Builds `mpm-sandbox:latest` |
| `ollama` *(profile)* | Local models: `docker compose --profile ollama up -d` |
| `caddy` *(profile)* | HTTPS on a cloud VM: set `MPM_DOMAIN` and `MPM_COOKIE_SECURE=true`, then `--profile caddy` |

</details>

<details>
<summary><b>Running without Docker (development)</b></summary>

<br />

```bash
make install-all      # backend/.venv and the frontend's node_modules
make run-backend      # FastAPI on :8000, SQLite in ./.mpm-data, no Redis
make run-frontend     # Next.js on :3000
```

Commands then run as local subprocesses **without isolation** (`MPM_SANDBOX_DRIVER=local`), and the UI warns about it.

</details>

<details>
<summary><b>Using local models with Ollama</b></summary>

<br />

Start Ollama on the host or with the `ollama` profile, then add the **Ollama** provider under Settings → Models. From Docker, the presets reach the host through `host.docker.internal`. Raise `OLLAMA_CONTEXT_LENGTH`: the default of 2–4K tokens is too small for agent work.

</details>

---

## 🕹 Using MPM

### Modes

| Mode | What the agent may do without asking |
|---|---|
| **Plan** | Read only |
| **Review** *(default)* | Edit freely in the worktree. Commands ask, unless they run the project's tests or are allowlisted |
| **Auto** *(default for tasks)* | Edit and run commands |
| **Full auto** | Like Auto |

In every mode, dangerous commands (`rm -rf /`, `git push --force`, `curl … | sh`…) ask, and pushes and pull requests happen only when you click. **Always allow** on an approval card adds a project rule.

<details>
<summary><b>Models and roles</b></summary>

<br />

- **Test** lists a provider's models and pings one. **Probe** checks streaming and tool calling.
- The **Main** role runs the agent. The **Fast** role does cheap jobs: summaries, commit messages, memory suggestions and the explore subagent. The **Reviewer** role checks finished tasks; left empty, it uses the task's own model.
- Each role is a fallback chain: MPM retries transient errors, then moves to the next model.
- Set per-model prices to see cost under Settings → System & usage, and give tasks a budget.

</details>

<details>
<summary><b>Projects and chat sessions</b></summary>

<br />

- **Add a project:** pick a folder under `/projects`, or clone a git URL (private GitHub repos work once GitHub is connected). MPM detects the languages and the test command.
- **Sessions** work on a branch `mpm/<slug>-<id>` in their own worktree, with the chat and tool cards, Changes, Files, Terminal and Tests, and a checkpoint menu to rewind.
- **Project settings:** test and setup commands, sandbox image, [services for tests](docs/environments.md) (Postgres, MySQL, Redis, MongoDB or any image), [internet access](docs/environments.md#internet-access) (package sites only, open or off), environment variables (secret-looking names are rejected), permission rules, extra instructions and memory options.
- **Long sessions:** old tool output is cleared first (it's saved, and the agent can read it back), then older turns are summarised. The header shows context use and the prompt-cache hit rate.

</details>

<details>
<summary><b>Tasks, GitHub and Jira</b></summary>

<br />

- **Connect** GitHub with a fine-grained token (Contents, Pull requests and Issues: read and write), and optionally Jira, under Settings → Integrations. Tokens are encrypted and never reach the agent or the sandbox.
- **Tasks** come from a description, GitHub issues or Jira tickets, several at once. Each runs as its own session on a fresh branch from the latest base, one at a time per project. Ticket text is passed to the model as data written by other people.
- **Create PR** shows what will be pushed and a description with a summary, the files, the test evidence and the verdict. Edit it and click. Later clicks push updates to the same PR.
- **PR #n** lists review comments. Tick the ones to address, and the agent works on them on the same branch.

</details>

---

## 🔑 Configuration

`.env` holds bootstrap values only; everything else is configured in the UI. See [.env.example](.env.example).

| Variable | Required | Purpose |
|---|:---:|---|
| `MPM_POSTGRES_PASSWORD` | ✅ | Password for the bundled Postgres |
| `MPM_MASTER_KEY` | ➖ | Encrypts stored secrets. Generated into the data volume if empty; back it up with the database |
| `MPM_SETUP_TOKEN` | ➖ | Code needed to create the first admin account. Required when others can reach MPM; `make env` generates it |
| `MPM_HOST_PROJECTS_DIR` | ✅ | Host folder with your repositories (absolute path) |
| `MPM_SANDBOX_DRIVER`, `MPM_SANDBOX_IMAGE`, `MPM_SANDBOX_CPUS`, `MPM_SANDBOX_MEMORY_MB` | ➖ | Where and how agent commands run |
| `MPM_SANDBOX_IDLE_MINUTES` | ➖ | Stop idle sessions' sandboxes after this long (default 10; 0 never) |
| `MPM_MAX_CONCURRENT_RUNS` | ➖ | Sessions that run at the same time (default 8). Each can use up to `MPM_SANDBOX_MEMORY_MB` plus its services, so use about 2 on an 8 GB server |
| `MPM_ALLOW_UNSANDBOXED` | ➖ | Allow `MPM_SANDBOX_DRIVER=local` on an MPM others can reach. Off by default, and unsafe |
| `MPM_TRUSTED_PROXIES` | ➖ | Proxies whose `X-Forwarded-For` is believed (default `web,caddy`). Add your own reverse proxy |
| `MPM_MEMORY_REFLECTION` | ➖ | Memory suggestions after sessions (on by default) |
| `MPM_TASK_REVIEW` | ➖ | The reviewer for finished tasks (on by default) |
| `MPM_PUBLIC_URL` | ➖ | Address of this MPM, used for links in pull requests |
| `MPM_WEB_PORT`, `MPM_WEB_BIND`, `MPM_API_PORT`, `MPM_API_BIND` | ➖ | Ports and bind addresses (localhost by default) |
| `MPM_DOMAIN`, `MPM_COOKIE_SECURE` | ➖ | HTTPS with the `caddy` profile |
| `MPM_DATABASE_URL`, `MPM_REDIS_URL` | ➖ | Local development without Docker |

---

## 🔐 Security model

| Boundary | What it means |
|---|---|
| **Login** | Always required. Creating the first admin account needs the setup code from the install. Failed sign-ins are limited per address and per account |
| **Secrets** | LLM keys and GitHub and Jira tokens are encrypted with `MPM_MASTER_KEY`. The API never returns them, and they never appear in the sandbox's environment or in a prompt |
| **Sandbox** | UID 1000, all capabilities dropped, CPU and memory limits. New projects can only reach package registries and the sites you add, so a malicious repository can't send your code elsewhere. It sees **only its own worktree** (read-write) and the repository's `.git` (read-only): not your checkout, your other repos or other sessions. Sandboxes can't reach each other over the network |
| **Approvals** | A convenience, not a boundary: running tests already runs code the agent wrote. The sandbox is the boundary. "Always allow" covers that exact command only |
| **Docker** | Only the gate has the Docker socket. It refuses privileged containers, host folders, host networks, root commands and any container that isn't this install's sandbox, so taking over the worker doesn't give away the machine. It has no secrets and no internet access |
| **Git** | Commits go through the agent's `git_commit` tool, run in the worker with hooks and `core.fsmonitor` disabled, against a git dir the worker recorded itself |
| **Telemetry** | None. MPM contacts only the model providers, GitHub, Jira and package or image registries you use |
| **Health** | `GET /healthz` (process up), `GET /readyz` (database and Redis reachable), `GET /api/system/status` (signed in; includes the worker heartbeat) |

> [!WARNING]
> Without Docker (`make run-backend`), commands run as local subprocesses with no isolation. Use it for development only. MPM refuses to do this when other people can reach it.

---

## 📁 Project structure

```
MPM-Build/
├── backend/
│   ├── app/
│   │   ├── agent/           # loop, tools, prompts, context, memory, sandbox, git, tasks, verification, delivery
│   │   ├── llm/             # gateway: presets, adapters, role chains, retries, usage and cost, probes
│   │   ├── integrations/    # GitHub and Jira clients
│   │   ├── retrieval/       # repository profile and symbol graph
│   │   ├── egress/          # package-sites-only internet access for sandboxes
│   │   ├── dockergate/      # the only code that can reach Docker, and the rules for it
│   │   ├── api/ auth/ core/ db/
│   │   └── benchmarks.py    # snapshot exporter (python -m app.benchmarks)
│   ├── migrations/          # Alembic
│   ├── tests/               # unit and end-to-end tests (scripted model, real git, fixture repos)
│   └── evals/               # agent evals and their baseline
├── frontend/nextjs/
│   ├── src/app/             # projects, settings, benchmarks, login and setup pages
│   ├── src/components/      # agent workspace, benchmark replay
│   └── benchmarks/          # exported snapshots, baked into the build
├── docker/                  # Dockerfiles for api, web and the sandbox; Caddyfile
├── docs/                    # design documents and README assets
├── scripts/make_env.py
├── docker-compose.yml
├── compose.release.yml      # the same stack from published images
├── Makefile
└── LICENSE, SECURITY.md, CONTRIBUTING.md, CHANGELOG.md, CODE_OF_CONDUCT.md
```

---

## 🧪 Development

```bash
make test        # backend tests
make lint        # ruff, tsc and eslint
make eval        # agent evals with a scripted model, checked against backend/evals/baseline.json
make eval MODEL=openai:<model> KEY=OPENAI_API_KEY RUNS=3       # the same evals on a real model
make benchmark-export PROJECT=<project> NAME="<run name>"      # snapshot a project's task runs for /benchmarks
```

[CI](.github/workflows/ci.yml) runs backend lint and tests, the scripted evals (which fail on token or step regressions), the frontend type-check, lint and build, and the Docker builds with a compose smoke test. The smoke test checks that a sandbox sees only its own worktree.

**Further reading:**
- 📐 [ARCHITECTURE.md](ARCHITECTURE.md): components, data model, a session end to end, permissions, the gateway and security boundaries
- 🧠 [docs/agent-context-and-memory.md](docs/agent-context-and-memory.md): prompt layout, context tiers, repository memory, repo map, explore subagent, evals
- 🧱 [docs/environments.md](docs/environments.md): services for tests, custom images, internet access
- 📦 [docs/releasing.md](docs/releasing.md): how a version is built, checked and published
- 🚚 [docs/delivery-and-tasks.md](docs/delivery-and-tasks.md): integrations, publishing, review follow-up, task mode, the gate and the queue

---

## 🗺 Roadmap

- [x] **Phase 0 to 2:** stack, login, secrets and worker · LLM gateway · agent workspace
- [x] **Sandbox isolation:** a container per session that sees only its own worktree
- [x] **Context and memory:** context tiers, repo map, explore subagent, approved project memory
- [x] **Delivery and task mode:** GitHub and Jira, pull requests, review follow-up, the verification gate and the queue
- [x] **Benchmarks:** exported snapshots with digests and step-by-step replay
- [x] **Test environments:** services next to the sandbox, and a second check in a clean one
- [x] **Safe self-hosting:** Docker gate, restricted network, setup code and sign-in limits
- [ ] **Upgrades:** a backup guide, and a tested upgrade from each release to the next
- [ ] **Demo site** with the recorded benchmarks
- [ ] **GitHub App** auth with per-repo installs and short-lived tokens
- [ ] **Webhooks** for PR comments and issue labels, and tasks that start from labelled issues or JQL
- [x] An **independent reviewer** that checks the diff against the ticket, on top of the gate
- [ ] **Context reset** with a structured handoff for very long tasks, chosen per model
- [ ] **Allowed paths:** a gate check that the diff stays inside them

---

## 🤝 Contributing

Bug reports, fixes and ideas are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) explains the setup and what a good change looks like, and [CHANGELOG.md](CHANGELOG.md) lists what changed. Please follow the [code of conduct](CODE_OF_CONDUCT.md), and report vulnerabilities [privately](SECURITY.md).

---

## 📜 History

MPM started as v0.1, a LangGraph pipeline that turned Jira tickets into patches through a fixed chain of agents. It was rebuilt in phases into the agent described here, and the v0.1 code was removed once task mode covered it. Its repository profiler and symbol graph live on in `backend/app/retrieval`; the rest is in the git history.

---

## 📄 License

[Apache License 2.0](LICENSE). You can use, change and sell it, as long as you keep the license and copyright notices and say what you changed.

---

<div align="center">

Built by [**Kaustubh Karnik**](https://github.com/kaustubh-karnik)

If MPM is useful to you, give it a ⭐

<img src="https://capsule-render.vercel.app/api?type=waving&color=C2410C&height=110&section=footer" width="100%" alt="" />

</div>
