# Agent context and memory

How the MPM agent decides what the model sees on each call, what it remembers across sessions, and how harness changes are measured. Code lives in `backend/app/agent/`.

## 1. Prompt layout (cache-friendly)

Every request has the same order:

1. **System prompt** (`prompts.build_system_prompt`), set once per session:
   - base rules and the mode rules;
   - the project and its test command;
   - the ranked repo map;
   - instruction files;
   - the memory index.
2. **Tools**, always the full list. Plan mode keeps every tool defined; the permission layer denies the ones that write.
3. **History**, append-only.

Earlier messages are rewritten only when a context tier fires (section 2). This keeps the prompt a growing prefix, which is what providers cache:
- On Anthropic, the adapter sets `cache_control` on the system block, the last tool and the newest message.
- OpenAI-compatible providers cache prefixes automatically.

**Token accounting.** `Usage.input_tokens` counts every prompt token, cached ones included. The Anthropic adapter adds cache reads and writes into it, so all providers report the same way. Cost prices cache reads at 0.1× and cache writes at 1.25× the input price (`gateway.CACHE_*_PRICE_FACTOR`).

**Where it shows.** The workspace header shows the context in use and the cache hit rate. Session totals include `cacheReadTokens` and `cacheWriteTokens`.

## 2. Context tiers (`context.py`, `loop.Agent.fit_context`)

Cheapest first. Every tier is recorded, so rewind still works and the UI shows a notice.

| Tier | When | What |
|---|---|---|
| 0: offload | every tool result | A result over `result_chars_for(window)` (8% of the window, 2–12K chars) is saved to `data/sessions/<id>/outputs/<call>.txt`. The model sees the head, the tail and a `read_output(id, offset, limit)` pointer. |
| 1: mask | estimate > 55% of window | Bodies of older, successful tool results become one-line placeholders that say how to get them back. Never masked: errors, the latest `run_tests`, and the newest results (within 10% of the window, at least 2). It masks well below the trigger, so it fires in occasional steps and doesn't break the cache on every call. A `<plan-reminder>` with the open todos is appended afterwards. |
| 2: summary | estimate > 80%, or the provider says the prompt is too long (then one retry) | The fast model writes a structured summary: goal, decisions, files, commands, open errors, next steps. Up to about 8K tokens of the user's own messages are kept verbatim. The newest ~30% of the window stays as is. The summary goes in as a user message, followed by a state block: changed files, todos, last test result, recently read paths, and the first lines of session notes. |

**Recitation.** Every 15 model calls, if the todo list changed, the open todos are appended as a `<plan-reminder>`.

**Session notes.** The `notes` tool writes to `data/sessions/<id>/notes.md`, outside the repo. The notes survive compaction.

## 3. Repository memory (`repo_memory.py`)

**Files.** Memory lives in the repo, in `.mpm/` by default (the folder is a project setting):
- `MEMORY.md` is the index. It groups one-line entries under Conventions, Commands & setup, Gotchas and Decisions.
- Longer lessons go to `memory/<slug>.md`, and the index links to them.
- The first 200 lines or 16 KB of the index go into the system prompt.

**Instruction files.** Root `AGENTS.md`, `MPM.md`, `CLAUDE.md` and `.cursorrules` are concatenated, up to 32 KiB. A subdirectory's `AGENTS.md` or `CLAUDE.md` is attached to the first `read_file` result from that directory.

**Suggest, then approve.** Nothing is written without the user.

1. **Suggestions come from two places:**
   - When a session goes idle after real work (at least 2 edit or command calls), the fast model reviews what happened and proposes up to five lessons ("reflection"; `MPM_MEMORY_REFLECTION`, and the project setting `memory_suggestions`).
   - The agent can also propose a lesson mid-session with `remember`.
2. **Every suggestion is screened** (`check_suggestion`):
   - secrets are redacted;
   - text that reads like instructions to an agent ("ignore previous instructions", "you must now…", `curl … | sh`) is rejected;
   - duplicate titles are dropped.
3. **The user decides on the chat card.** They can accept, edit then accept, or dismiss. An accepted lesson is written into the **session's worktree**: it appears in Changes, is checkpointed, and ships with the commit or PR, so the team reviews memory like code.
4. **Once it is merged**, new sessions load it. The project settings drawer shows the file as it is on the base branch, plus the number of suggestions still waiting.

**API.**
- `GET /api/sessions/{id}/memory`
- `POST /api/sessions/{id}/memory/{suggestionId}` with `{decision, section?, title?, body?}`
- `GET /api/projects/{id}/memory`

## 4. Codebase orientation (`repomap.py`, `tools/`)

**Ranked repo map.** No embeddings. Files are scanned for what they define (Python through `ast`; regex patterns for JS/TS, Go, Rust, JVM languages, Ruby, PHP, C/C++) and for the identifiers they use. File A links to file B when A uses a name B defines. PageRank orders files by how much code depends on them.
- **In the system prompt:** the top files with their signatures and line numbers, sized by window: 400 tokens at ≤16K, 1K by default, 2K at ≥128K.
- **On demand:** the `repo_map(focus=[paths or symbols])` tool personalizes the ranking. It lists the file that defines a focused symbol first, then the files that use it.
- **Cost:** scans are cached per file by mtime and size.

**Interface details.**
- `read_file` returns 400-line windows with a "next" hint.
- `grep` returns at most 100 matches plus a count of the rest.
- After `edit_file`, `multi_edit` and `write_file`, the file gets a syntax check (`lint.py`):
  - Python is compiled in-process;
  - JSON and TOML are parsed;
  - `.js` files go through `node --check`.

  Nothing is executed. A new syntax error comes back in the tool result (the edit is kept) so the agent fixes it at once.

## 5. Explore subagent (`subagent.py`)

The `explore(task, focus?)` tool runs a nested loop in a clean, in-memory context:
- **Tools:** read-only only (list, glob, grep, read, find_relevant_files, repo_map, read_output, git read commands).
- **Model:** the Fast role, falling back to Main.
- **Budget:** at most 25 tool calls. When the budget runs out, a final call without tools forces the report.
- **Report:** at most ~1,500 tokens. Only the report enters the main context.
- **UI:** steps stream as `subagent.*` events and show nested under the explore card.
- **Accounting:** its tokens count towards the session.
- **Nesting:** one level only; the explorer has no `explore` tool.

## 6. Evals (`backend/evals/`)

Five fixture tasks:
- `py_coupon`, `node_cart`;
- `monorepo_tax` (uses `explore`);
- `no_tests_tempconv` (repo without tests; a hidden check decides);
- `long_session` (12K window; forces compaction).

Each task runs through the real API and loop in a throwaway data dir. Success means the hidden check passes **and** the expected files changed. The report also gives model calls, tool calls, estimated prompt tokens, peak context, provider tokens, cache reads, cost, compactions and time.

```bash
cd backend
python -m evals.run                    # scripted model, deterministic
python -m evals.run --check            # fail on regressions vs evals/baseline.json (what CI runs)
python -m evals.run --update-baseline  # after an intended change: commit the new baseline with it
python -m evals.run --model openai:<model> --api-key-env OPENAI_API_KEY --runs 3
python -m evals.run --model openai-compatible:<model> --base-url http://localhost:11434/v1 --tasks py_coupon
```

**What `--check` fails on:** a lower success rate, more model calls, or more than 10% more prompt tokens than the baseline.

**Why the baseline matters.** Harness changes tend to add tokens quietly. The first runs here caught exactly that: on a 12K window, the old fixed 12K-character result cap made compaction fire on almost every call.

## 7. Task mode: what was built, and what is still a design note

Task mode shipped in Phase 3; see [delivery-and-tasks.md](delivery-and-tasks.md). From the notes made here:

**Built**
- **A deterministic verification gate.** MPM runs the tests before the agent starts (the baseline) and again when it stops. The verdict comes from comparing the two runs, never from the model's own claim. Deleted tests and lost assertions are flagged for review. Up to two recovery rounds send the evidence back to the agent.
- **Ticket text is data.** Issue and Jira text is wrapped in `<ticket>` and labelled as written by other people.

**Still design notes (not built)**
- **Progress file.** A long autonomous task would keep `data/sessions/<id>/progress.md` with the goal, a checklist and what has been verified, plus a checkpoint commit per verified step. A resumed run would read it and `git log` first.
- **Context reset as an alternative to compaction,** for models that do worse in long contexts or have small windows. The run would end with a structured handoff (progress file, todos, diff stat, last test result, memory index), and a fresh run would start from that alone. This would be chosen per model.
- **Separate evaluator.** A reviewer subagent (the `explore` machinery with a skeptical prompt and read-only tools) would check the diff against the task and the evidence before delivery, at most twice. It would add judgement on top of the gate, never replace it.
- **Allowed paths.** The gate does not yet check that the diff stays inside allowed paths.
- **Memory in task mode.** Reflection suggestions from autonomous runs work as in chat sessions (cards you approve). Attaching them to the PR description is not built.

## Tunables

| Setting | Where | Default |
|---|---|---|
| Mask / compact thresholds | `context.MASK_AT`, `COMPACT_AT` | 55% / 80% |
| Result cap | `context.result_chars_for` | 8% of window, 2–12K chars |
| Memory folder, suggestions on/off | Project settings (`memory_dir`, `memory_suggestions`) | `.mpm`, on |
| Reflection after sessions | `MPM_MEMORY_REFLECTION` | true |
| Repo map size | `repomap.map_tokens_for` | 400 / 1024 / 2048 tokens |
| Explorer budget | `subagent.MAX_CALLS`, `MAX_REPORT_TOKENS` | 25 calls, 1,500 tokens |
