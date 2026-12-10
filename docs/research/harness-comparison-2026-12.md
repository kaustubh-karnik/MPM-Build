# Domyn Agents vs MPM, and what the latest harness research says (Dec 2026)

Research notes, written on 2026-12-10. Domyn's benchmark numbers are the company's own; independent leaderboard results are still pending. Where a number comes from a model summary of a page rather than the page text, it is marked *(summary)*.

## 1. What Domyn Agents is

Domyn Agents is an open-source CLI (`domyn run`) and Python library (`domyn.agents`). It is Apache-2.0, needs Python 3.12 or later, and was released on 9 December 2026 (docs v0.5.5).

- **Process split.** The agent loop, approvals, credentials, memory, hooks and event stream run on the host. Commands, file tools and the browser run in one Docker container per conversation, which is removed when the conversation ends.
  - On Windows the container backend isn't supported yet. With `auto` it runs tools **on the host**, and `backend: docker` refuses to start.
  - When Docker isn't running it falls back to the host, with a warning.
- **Container.**
  - Mounts:
    - The workspace is mounted read-write at its real path.
    - Skill folders are mounted read-write.
    - `.git/hooks` and `.git/config` are read-only.
  - Not mounted: the home folder, API keys, approvals, history and the Docker socket.
  - Environment: isolated by default, so only an explicit `allowed_env` list gets in.
  - Limits: 2 GB of memory by default, plus configurable `cpus` and `pids_limit`.
- **Network policy** (`docker.allowed_network`):
  - `public` (the default) allows HTTPS on port 443 to public addresses only. Localhost, the LAN, cloud metadata, plain HTTP and other ports are all blocked.
  - A host list allows only those hosts, plus PyPI and npm.
  - `none` allows nothing.
  
  Domyn's own docs say this does **not** stop exfiltration to a public site.
- **Approvals.**
  - Scopes: once, this exact call for the conversation, project, always, or a wildcard pattern for the conversation.
  - Compound commands (`a && b`) match only when every part matches. Commands that wrap other commands (`bash -c`, `sudo`, `xargs`) are never offered a pattern.
  - Order: a hardline deny list (`rm -rf /`, `dd` to a device, `curl | sh`, fork bombs) → deny rules → remembered approvals → hooks → ask the user.
  - `/auto` skips approvals.
- **Hooks.** Seven phases:
  - `pre_agent_call`, `post_agent_call`
  - `pre_tool_approval` (returns allow or deny)
  - `pre_tool_call` (rewrites arguments)
  - `post_tool_call` (rewrites the result)
  - `pre_llm_call` (rewrites headers and payload)
  - `on_agent_event`
  
  A hook can be a Python function or an HTTP endpoint (POST JSON, expects 200 + JSON back). Updaters run in sequence and listeners run concurrently.
- **Agents as YAML.**
  - `version: "1.0"`, `entrypoint`, `llm_providers`, `planner_strategies`, `context_managers`, `tools`, `tool_bundles`, `mcp_servers`, `oauth_providers`, `hooks` and `agents`.
  - `domyn export` writes a portable folder without keys, approvals, history or memory.
- **Context compaction.**
  - Threshold: `min(max_context_tokens, window − reserve)`, where the reserve is the provider's `max_tokens`, or 16,384.
  - Kept: the system prompt, the first message and the last 20,000 tokens.
  - Phase 1 prunes every tool output **over 200 characters** before the kept tail, leaving a `read_tool_result(id)` pointer.
  - Phase 2 has the model summarize the middle, only if pruning wasn't enough.
  - If the provider rejects a request for being too long, it compacts to about half and retries once.
  - Tool results are capped at 20,000 characters (head + tail).
- **Memory.**
  - One markdown file: `# Memory`, one bullet per memory, with an HTML comment holding metadata.
  - Recalled with BM25 at the start of each turn. Each memory is capped at 500 characters, about 10,000 characters in total.
  - `remember`, `recall` and `forget` tools in "agentic" mode, or saved automatically after each turn.
- **Sub-agents.**
  - Each sub-agent is exposed as a tool.
  - Parallel handoffs: up to 8 calls, depth 3.
  - `context_visibility` (standard / peers / global) controls which history each sub-agent can see.
- **Long commands.** A 2-minute timeout, after which the command **keeps running in the background** with a handle (`/ps`, `/stop`).
- **Planner.** Native tool calls with a required `reasoning` argument (`tool_use_thought`), and a text protocol (`react`) for models without tool calling. 25 iterations by default.

### The benchmark claim, read carefully
- **Board:** the Hugging Face Harness Leaderboard holds the model, weights and reasoning effort fixed and swaps only the harness. Each harness runs 3 attempts × 198 tasks (Terminal-Bench 2.1: 87, DeepSWE v1.1: 111). There are no step, token or cost caps. A pass counts as a fail if the agent saw the answer. "Tied" means the 95% bootstrap CI of the paired difference covers 0.
- **Domyn's own run** (snapshot of 3 December, 18 harnesses), on DeepSeek-V4.1-Flash:
  | Harness | Score | Cost per trial |
  |---|---|---|
  | Domyn | 72.0% (CI 65.8–78.1) | $0.060 |
  | Grok Build | 72.0% | $0.075 |
  | Codex | 70.9% | $0.063 |
  | Claude Code | 70.0% | $0.097 |
  
  On GLM-5.3-Flash:
  | Harness | Score | Cost per trial |
  |---|---|---|
  | Domyn | 71.7% | $0.160 |
  | Pi | 65.3% | $0.156 |
  | Grok Build | 66.4% | $0.176 |
  | Claude Code | 61.6% | $0.184 |
- **Caveats:** these are internal runs on Domyn's own infrastructure. The independent leaderboard entry is pending, and the press release says 17 systems in one place and 18 in another. The top scores sit inside each other's confidence intervals: "tied for #1" means "not statistically worse", not "better". The real differentiator is cost, and even that edge is small: $0.060 vs Codex's $0.063.
- **Why it's cheaper.** Domyn gives no reason. My inference from its defaults: aggressive pruning (anything over 200 characters before the tail), a 20K result cap, compaction tuned for headless use (`prune_target` 0.8), and a prefix that keeps the provider cache warm. The leaderboard's cost depends heavily on cached-input pricing: DeepSeek cached input is $0.002 per million tokens vs $0.13 uncached.

## 2. What the research says (2026)

| Finding | Source |
|---|---|
| Swapping the harness moves a score by up to 24 points. **Model rankings reverse across harnesses.** On Terminal-Bench 4, Claude beats GPT by 7.9 points in OpenHands but loses by 30.2 in PI. Codex is never GPT's best harness. | arXiv 2610.00917; leaderboard notes |
| **Cost is driven by the number of calls and by cache hits.** GPT-6 on TB4: PI 60.3% at $4.66/task with 2,560 calls vs DSH 52.4% at $19.94 with 11,879 calls. openJiuwen serves 94–99% of input from cache; the others serve 49–77%. | 2610.00917 |
| **Tool output re-sent on every call is the biggest cost lever.** Claude Code sent 6.78M characters of tool output in one run vs 277K for a lean harness, and both lab harnesses scored **0.00** off their home model (wrong context window, assuming image input). | kw-bench, 2610.36405 *(summary)* |
| **Context management mostly prevents overflow failures, and matters most when the window is small.** The managed-vs-none gap is +35.7 points at 32K and +2.7 at 128K. **Rule-based elision before LLM summarization is the most efficient.** Making elided content recoverable gave *no* accuracy gain: 56% of settings never called recall. | 2609.20804 |
| **Planning** is a scaffold for weak models (a 30B model's success fell from 25.2% to 13.6% without it) and a **cost saver** for strong ones (−30% cost, ±2 points). Bash-only cut a strong model's cost by 53% (65.8% → 69.4%, 550B), while a model weak at bash fell 68.6% → 45.4%. | 2609.20804 |
| **Failures are usually harness defaults:** a shell with no timeout (34 PI runs blocked forever); a 30-second timeout with forced backgrounding; killing background servers at the end of a task (DSH passed 2/36 server tasks vs 36/36 for others); always sending `temperature 0.2` (0/333 passes on one model); stopping on the first reply without a tool call; **not sending reasoning back** (OpenHands carried reasoning on about 2% of DeepSeek calls before the fix, over 99% after). | HF leaderboard changelog; dev.to DSH write-up; 2610.00917 |
| **Self-verification lies.** In 35 of 45 failed openJiuwen TB4 runs, the final report claimed every requirement was verified. Verification should be explicit and tied to the requirements. | 2610.00917; 2605.13357 |
| **Improve tools, middleware and memory rather than the system prompt.** In AHE's automatic harness evolution, prompt-only changes *lost* 2.3 points, memory alone gained +5.6 and tools alone +3.3. Total: 69.7% → 77.0% on TB2. The evolved harness transferred to DeepSeek-V4-Flash (+10.1 points) and used 12% fewer tokens on SWE-bench. Agents cannot predict their own regressions (11.8% precision). | 2604.25850 *(table values summary)* |
| **Durable state, phase-local context and executable runbooks** (lessons from postmortems turned into checked preconditions) took DeepSeek-V4-Flash from 82.7% to 88.1% on TB2.1, for about $15 per scoring run. | StateM, 2608.15089 (abstract only) |
| **Poll instead of sleeping.** Fixed sleeps used a quarter to a third of the time budget. Evaluate on a variance-weighted subset of tasks: 80% fewer evals, same result. | Task-CoEvolve, 2608.20169 |
| **Inertia defeats long tasks:** keeping many weak signals alive across a long session. Keep an explicit checklist and review it before finishing. | kw-bench |

## 3. MPM vs Domyn, point by point

| Area | MPM today | Domyn | Verdict |
|---|---|---|---|
| Product shape | Multi-user web app + API + worker. Sessions, Task queue, GitHub PRs. | CLI + Python library. Single user. | Different products. Domyn is an embeddable runtime; MPM is a team service. |
| Isolation | A sandbox container per session: non-root, only its own worktree read-write, `.git` read-only, git hooks disabled on the worker, secrets only in the worker. **On every OS.** | A container per conversation, but **host execution on Windows** or when Docker is down. | **MPM is stronger.** |
| Network | `network: on/off` only. When on, it's a full bridge: LAN, cloud metadata and any port are reachable. | 443-only to public addresses, a host allowlist, or none. | **Domyn is stronger.** This is MPM's biggest gap. |
| Long and background commands | 300 s default (max 1,800); on timeout the whole process group is killed. No background-job handles. | 2-minute timeout, then keeps running in the background with handles. | **Domyn is better** for dev servers and watchers. |
| Context | Tier 0 restorable output (12K shown, 30K kept), tier 1 masking at 55%, tier 2 structured summary at 80%, reactive compaction on overflow errors, cache-stable prefix, Anthropic `cache_control`. | Two-phase prune (>200 chars) then summary, reactive compaction. | Roughly equal. MPM is more cache-aware; Domyn prunes harder (cheaper). |
| Reasoning models | Parses `reasoning_content` but **never sends it back**. No `reasoning_effort` setting. | Has a `reasoning: carry` option (default). | **A gap in MPM.** It costs accuracy on DeepSeek, GLM and Qwen thinking models. |
| Hooks | None. Only built-in permission rules. | 7 phases, Python or HTTP. | **Domyn.** |
| Portable config | Settings live in the DB. Repo memory is in `.mpm/`. | One YAML agent file, export/import. | **Domyn.** |
| Approvals | Modes, per-tool rules with fnmatch, compound-command detection, dangerous-command list, publishing always asks. | Similar, plus a "pattern for this conversation" scope. | About equal. |
| Memory | `.mpm/MEMORY.md` in the repo. The agent suggests and a human approves. Ships in the PR. | Local markdown with BM25 recall; the agent writes directly. | **MPM** is safer for teams; Domyn is lower-friction. |
| Verification | A deterministic gate (baseline → after, tampered-test warnings, recovery rounds). | No equivalent (it's a general agent). | **MPM.** This is what the 2610.00917 failure data argues for. |
| Sub-agents | One read-only `explore` sub-agent, one level. | Any number, parallel (8), depth 3, visibility scopes. | **Domyn** has more; MPM's covers the main use. |
| Step cap | 60 model calls per run, then pause. Task mode stops there too. | 25 per call by default (configurable). The leaderboard runs uncapped. | Needs tuning for Task mode. |
| Measured performance | Scripted evals only. Never run on Terminal-Bench or DeepSWE. | Claims 72% / $0.060 (unverified). | **Unknown for MPM.** We can't claim a comparison until we run it. |

## 4. What to build, in priority order, and what each change causes

### P0: small changes with large effects

**1. Send reasoning back to the provider, and add a `reasoning_effort` setting.**
- *Change:* store the assistant's `reasoning` with the message and send it back as `reasoning_content` for OpenAI-compatible providers that use it (DeepSeek, GLM, Qwen via vLLM). Preserve signed `thinking` blocks for Anthropic when extended thinking is on. Add `reasoning_effort` (none/low/medium/high) per model, and never send `temperature` unless the user set it (MPM already does that).
- *Fixes:* thinking models lose their chain of thought between tool calls. The leaderboard counted this as a scoring fault for OpenHands and Copilot CLI. Some providers also refuse tool-call turns that are missing reasoning.
- *Side effects:* more input tokens, though they are mostly cached prefix. Some providers reject unknown fields, so make it a per-model flag (`carry_reasoning`), defaulting to on for known families. Compaction must drop old reasoning.

**2. Egress policy for the sandbox (`network: public | allowlist | none`).**
- *Change:* put sandboxes on an internal Docker network with no default route. Add a small egress proxy container that allows only `CONNECT` to port 443 on public IPs, or a host list. Set `HTTPS_PROXY` in the sandbox. Block 169.254.169.254, RFC1918, the compose network (postgres, redis, api) and the Docker host. Settings live per project, with a sensible default allowlist (PyPI, npm, GitHub, crates, Go proxy).
- *Fixes:* a prompt-injected agent reaching internal services, cloud metadata credentials, or the MPM database on the same host. Today `network: on` gives the sandbox the whole LAN.
- *Side effects:*
  - Plain-HTTP or private registries break until they're allowlisted, so error messages must say "blocked by network policy".
  - Tools that ignore `HTTPS_PROXY` fail closed, which is intended.
  - It doesn't stop exfiltration to an allowed public host (Domyn has the same limit), so approvals and secret isolation still matter.
  - One more container in compose.

**3. Background processes and smarter timeouts.**
- *Change:*
  - `run_command(background=true)` returns a handle. Add `process_list`, `process_output(handle, tail)` and `process_stop(handle)`.
  - A foreground command still running after N seconds (default 120) moves to the background instead of being killed; the model gets the handle and partial output.
  - Background processes live until the session ends or the sandbox goes idle, which needs the idle reaper we noted after the e2e run.
- *Fixes:*
  - "Start the dev server, then curl it" works.
  - Hung commands no longer burn 300 s.
  - Watchers no longer block.
  - This addresses two failure modes on the leaderboard: blocked shells, and killed servers.
- *Side effects:* orphan processes use sandbox CPU and memory, so cap concurrent background jobs at 5 and add a sandbox `pids_limit` (already set). The UI needs a small "running processes" list.

**4. Make the step cap per mode and per project.**
- *Change:* `MAX_MODEL_CALLS_PER_RUN` becomes a project setting. Default it to 60 in chat and about 200 in Task mode, with the USD budget as the real limit.
- *Fixes:* autonomous tasks pausing in the middle of their work after 60 calls. That looks like a failure in the queue, and blocks the next task.
- *Side effects:* runaway tasks can cost more, so the budget field must have a default for tasks (for example $2).

### P1: extensibility and portability

**5. Hooks.**
- *Change:* phases `pre_tool_call` (allow, deny or rewrite), `post_tool_call` (rewrite or redact), `pre_llm_call` (headers), `on_event` (audit). Start with **HTTP hooks only** (a webhook URL with an HMAC signature and a timeout), configured by an admin. In-process Python hooks would run inside the worker, which holds the secrets, so leave them out.
- *Fixes:* company policy (block `terraform apply`, redact customer data from outputs), audit logs sent to a SIEM, and custom approvals, all without forking MPM.
- *Side effects:* every tool call gains latency (keep timeouts at about 2 s, fail-open or fail-closed per hook). A broken hook can stall all sessions, so add a circuit breaker. Hook events show in the timeline.

**6. `.mpm/agent.yaml`: an agent profile that lives in the repo.**
- *Change:* commit-able per-repo settings: test, lint and build commands, permission rules, mode default, network allowlist, step and budget limits, extra instructions, model **role names** (never keys). The precedence order needs to be decided: DB admin settings > repo file > defaults, with a UI showing where each value comes from. Export and import go through the API.
- *Fixes:* configuration reviewed in PRs and shared with the team, and reproducible runs. It matches what we already do for memory.
- *Side effects:* a repo file can try to loosen permissions, so the repo file may only **tighten** security settings; it can never widen network or auto-approve. Schema versioning is needed.

**7. Measure MPM on the same benchmark.**
- *Change:* a Harbor adapter (the leaderboard's runner) that drives MPM headless in Task mode. Run Terminal-Bench 2.1 plus DeepSWE with DeepSeek-V4.1-Flash, 1 attempt first. Extend `backend/evals` to report cost per task, cache-hit rate and call count. Use a variance-weighted subset of tasks for day-to-day checks (Task-CoEvolve).
- *Fixes:* we can't say whether MPM is better or worse than Domyn without this. Every harness change can then be checked for regressions in tokens and success rate.
- *Side effects:* the money cost: about 198 tasks × ~$0.06–0.10 ≈ $12–20 per attempt pass with DeepSeek-V4.1-Flash. It also takes engineering time for the adapter, plus Harbor's sandbox in place of ours.

### P2: worth doing after measuring

**8. Cheaper context when measurements justify it.** Domyn prunes anything over 200 characters before the kept tail; MPM masks only from 55%. Try a stricter tier 1 (mask outputs over 1–2K characters once they fall outside the last 10 calls) and compare cost on the benchmark. Papers say rule-based elision is the efficient part. Keep `read_output`: it's cheap, even if it is rarely used.

**9. A "pending checks" list and requirement-linked verification.** Let the agent keep an explicit checklist (acceptance criteria parsed from the task or issue) and require each item to be ticked with evidence before finishing (kw-bench's "inertia" finding). Our gate already covers tests; this covers requirements that tests don't.

**10. Runbooks from postmortems (StateM- and AHE-style).** When a task fails the gate, have the fast model propose a *checked precondition* (for example "run `npm ci` before tests in this repo") as a memory suggestion. The existing approve flow keeps a human in charge. AHE found memory and tool changes beat prompt changes.

**11. Parallel explore sub-agents.** Allow 2–4 concurrent `explore` calls with separate budgets. Useful for large repos; low priority.

### Not worth copying
- Domyn's **host fallback** when Docker is unavailable. MPM's "no Docker, no sandbox" (local dev is the exception) is the safer default.
- Agents writing memory directly. Our approval step is the point.
- A required `reasoning` argument on every tool call (`tool_use_thought`): it adds tokens for models that already reason natively.

## 5. Suggested order

**Status (2026-12-10):** P0-1 (reasoning carry-over and effort) and P0-4 (step cap per mode/project, default task budget) are built.

1. P0-1 (reasoning carry-over) and P0-4 (step cap): about a day, low risk.
2. P0-3 (background processes + idle reaper): 2–3 days.
3. P0-2 (egress proxy): 2–3 days, plus CI isolation tests ("can't reach 169.254.169.254, postgres or the LAN; can reach pypi.org:443").
4. P1-7 (benchmark adapter): run before and after 1–3 to see the effect.
5. P1-5 (HTTP hooks) and P1-6 (`.mpm/agent.yaml`).
6. P2 items, driven by benchmark results.

## Sources
**Domyn**
- [Domyn launch blog](https://www.domyn.com/blog/domyn-agents-open-source-harness-everyone-including-enterprise)
- [Domyn press release (IT)](https://www.domyn.com/notizie/domyn-lazienda-europea-sfida-claude-code-con-un-sistema-operativo-per-agenti-ai-piu-economico-e-open-source)
- [GitHub: DomynAI/domyn-agents](https://github.com/DomynAI/domyn-agents)
- Docs v0.5.5:
  - [Introduction](https://domynai.github.io/domyn-agents/v0.5.5/)
  - [YAML schema](https://github.com/DomynAI/domyn-agents/blob/main/docs/docs/reference/yaml-schema.md)
  - [Hooks](https://github.com/DomynAI/domyn-agents/blob/main/docs/docs/guides/hooks.md)
  - [Approvals](https://github.com/DomynAI/domyn-agents/blob/main/docs/docs/guides/approvals.md)
  - [Tools and sandbox](https://github.com/DomynAI/domyn-agents/blob/main/docs/docs/cli/tools-and-approvals.md)
  - [Context compaction](https://domynai.github.io/domyn-agents/v0.5.5/guides/context-compaction)
  - [Memory](https://domynai.github.io/domyn-agents/v0.5.5/guides/conversations-and-memory)
  - [Orchestration](https://domynai.github.io/domyn-agents/v0.5.5/guides/orchestration)
  - [Events](https://domynai.github.io/domyn-agents/v0.5.5/guides/events-and-streaming)
  - [Planner strategies](https://domynai.github.io/domyn-agents/v0.5.5/guides/planner-strategies)

**Third-party write-ups**
- [MindStudio setup write-up](https://www.mindstudio.ai/blog/domyn-agents-qwen4-setup)
- [Helix: Domyn Edge on vLLM](https://helix.ml/blog/domyn-edge-on-ramjet)

**Leaderboard**
- [HF Harness Leaderboard (README and CHANGELOG)](https://huggingface.co/spaces/joelniklaus/harness-leaderboard)
- [AgentField leaderboard post](https://agentfield.ai/blog/harness-leaderboard)
- [DeepSeek Harness vs Hermes: one flaw](https://dev.to/shamuddin/deepseek-harness-vs-hermes-agent-tied-first-one-flaw-3klp)

**Papers**
- [arXiv 2609.20804: Empirical study of harness design](https://arxiv.org/abs/2609.20804)
- [arXiv 2610.00917: Model-harness interactions](https://arxiv.org/abs/2610.00917)
- [arXiv 2605.13357: AI Harness Engineering](https://arxiv.org/abs/2605.13357)
- [arXiv 2610.36405: kw-bench](https://arxiv.org/abs/2610.36405)
- [arXiv 2608.15089: StateM](https://arxiv.org/abs/2608.15089)
- [arXiv 2608.20169: Task-CoEvolve](https://arxiv.org/abs/2608.20169)
- [arXiv 2604.25850: Agentic Harness Engineering](https://arxiv.org/abs/2604.25850)
- [arXiv 2604.14228: Claude Code design space](https://arxiv.org/html/2604.14228v1)
- [arXiv 2603.25723: Natural-language agent harnesses](https://arxiv.org/html/2603.25723v1)

**Earlier research** (Part B plan): the 22 sources on context engineering, compaction and memory (Anthropic, Manus, Codex, OpenHands, Aider, SWE-agent, Letta, CompactionBench and others).
