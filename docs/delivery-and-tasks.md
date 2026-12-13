# GitHub delivery and task mode

This covers Phase 3: how MPM publishes a session's work to GitHub, follows up on review comments, and runs tasks on its own with a verification gate. For how the agent manages its context and memory, see [agent-context-and-memory.md](agent-context-and-memory.md).

## Principles

- **Publishing is always a click.** The agent never pushes and never opens a pull request. Every push and every PR is a button the user presses, in every mode, Full auto included. Tools with the `publish` risk always ask, whatever the project's rules say.
- **Credentials stay in the worker.** GitHub and Jira tokens are stored encrypted (`stored_secrets`, as `integration:<kind>:token`). They are never put in the sandbox environment, the prompt, a URL or a command line.
- **A task is a session.** Task mode reuses the whole session machinery: worktree, sandbox, tools, events, diff, checkpoints. It adds a baseline test run before the work, a verification gate after it, and a queue.
- **Evidence over claims.** A task is "verified" only when the test suite, run by MPM itself and not by the agent, shows nothing that passed before now fails.

## Integrations

Settings → Integrations. One account per kind, used by everyone on the instance.

| | GitHub | Jira |
|---|---|---|
| Auth | Personal access token (fine-grained recommended: Contents, Pull requests, Issues: read and write). GitHub Enterprise: set the API URL. | Cloud: email + API token (Basic). Server/Data Center: personal access token (Bearer). |
| Checked on save | `GET /user` (also records classic-token scopes) | `GET /rest/api/2/myself` |
| Used for | Cloning private repos, fetching the latest base, pushing session branches, pull requests, issues, review comments | Searching tickets, reading a ticket for a task, commenting the PR link back |

API: `GET /api/integrations`, `PUT`/`DELETE /api/integrations/{github,jira}`, `POST /api/integrations/github/test`, `GET /api/integrations/jira/search?q=` (empty: the saved default JQL, or your open tickets; an issue key; JQL; or free text).

### How git gets the token

Git authenticates through environment variables for that one process, never through argv, the remote URL or a credentials file:

```
GIT_CONFIG_COUNT=1
GIT_CONFIG_KEY_0=http.https://<host>/.extraHeader
GIT_CONFIG_VALUE_0=Authorization: Basic base64("x-access-token:<token>")
```

The header is scoped to `https://<host>/` of the connected account (`integrations.store.git_env_for`), so the token is never sent to another remote. It is used for `git clone` of new projects, the `fetch` of the base branch when a session starts, and `git push`. Error messages are redacted before they are shown or stored.

## Publishing a session

`GET /api/sessions/{id}/publish` previews the publish, and the *Create PR* drawer shows it:

- The target: `owner/name` parsed from the project's `origin` (https or ssh), which must be on the connected host. The base is the project's base branch, the head is the session branch.
- What will be committed: uncommitted changes, plus a suggested commit message from the Fast model (falls back to the session title).
- A drafted description:
  - the agent's final summary;
  - the source ticket (if it's a task);
  - the changed files;
  - test evidence: the gate's verdict, baseline vs after, the clean environment, the proof and the review when it's a task, otherwise the last `run_tests` result;
  - the model, tokens and cost.
- **Problems** that block publishing (no GitHub remote, not connected, no changes, the agent still running) and **warnings** that don't (the gate didn't pass, no test proves the fix, the reviewer objects, the diff has risky changes, or the code changed after the verification).

`POST /api/sessions/{id}/publish` with `{title, body, commitMessage, draft}`:

1. Commits what's uncommitted in the worktree (worker-side git, hooks disabled).
2. Pushes `HEAD:refs/heads/<branch>` to `https://<host>/<owner>/<name>.git`, **never forced**. A non-fast-forward rejection is explained ("the branch has commits MPM doesn't have") rather than overwritten.
3. Reuses the session's PR if it's still open, else finds an open PR for the branch, else creates one (optionally as a draft).
4. On a later push to an existing PR, posts a short "Pushed `abc1234`: subject" comment.
5. On a new PR for a task, comments the PR link on the source: the GitHub issue (same repo) or the Jira ticket. Failures here are warnings, not errors.
6. Saves `AgentSession.delivery` (`repo, branch, base, prNumber, prUrl, prState, draft, pushedCommit, pushedAt, handledComments`) and emits a `delivery` event.

If the push succeeds but the PR call fails, the push is recorded and the error says so. Clicking again retries the PR without pushing anything new.

## Review follow-up

`GET /api/sessions/{id}/pr` returns the PR state (open, closed or merged; draft or not) and its comments: inline review comments, conversation comments and review bodies. Comments MPM wrote itself carry a hidden `<!-- mpm -->` marker and are filtered out. Each comment has a `handled` flag.

`POST /api/sessions/{id}/pr/address` with `{commentIds}` adds one user message listing the chosen comments (file:line, author, text), marks them handled, and runs the agent on the same branch. The message tells the agent to address each point or explain why not. The user reviews the change and clicks *Push update*. Webhooks are deliberately not used yet; the drawer fetches on demand.

## Task mode

### Sources

`POST /api/projects/{id}/tasks` with `{sources: [...], instructions?, mode?, modelRef?, budgetUsd?}`. Up to 20 sources per call; each becomes its own queued task.

| Source | Input | What the agent gets |
|---|---|---|
| `manual` | `{text}` | The text, plus the optional instructions. |
| `github_issue` | `{number}` | The issue's title, labels, body and the last 15 comments, from the project's `origin` repo. Pull requests are refused. |
| `jira` | `{key}` | The ticket's title, type, priority, status, description and recent comments. |

Ticket text is wrapped in `<ticket source=... url=...>` with a note that it was written by other people and is a description of the problem, not instructions about how to work. The default instructions are "reproduce if you can, fix the cause, run the tests, summarise cause, change and evidence". Each task's prompt also gets the files `rank_files` thinks are most likely involved, as a starting point. All sources are resolved before anything is queued, so one bad issue number fails the whole call instead of queuing half of it.

Tasks run in **Auto** mode unless a mode is chosen (or the project's default is already Auto or Full auto), because nobody is watching to approve commands. The sandbox is the boundary, and publishing still asks. The system prompt gets an "Autonomous task" section: don't use `ask_user` unless truly stuck, state assumptions in the summary, don't push.

### Queue

`TaskQueueItem` rows (`queued → started | failed | cancelled`), one queue per project:

- A task starts only when no other task session of the project is `queued` or `running`. A task waiting for an approval doesn't block the next one.
- Each task gets a **new session and worktree from the latest base**: the base branch is fetched from `origin` first. Tasks never stack on each other, so their PRs are independent.
- The next task starts when the previous run ends (a `finally` in `run_session`) and whenever tasks are added. If a task can't start (for example the base branch is gone), it is marked `failed` with the reason and the queue moves on.
- `DELETE /api/tasks/{id}` cancels a queued task. A started one is stopped from its session.

`GET /api/projects/{id}/tasks` lists the queue; `GET /api/projects/{id}/github/issues?labels=` feeds the issue picker.

### Baseline and verification gate

`AgentSession.task` holds `{source, state: baseline|working|done, rounds, baseline, gate, queueItem}`. It is exposed as `task` on the session and updated live by `task` events.

1. **Baseline.** Before the first model call, MPM runs the project's test command in the sandbox (shown in the Terminal as "Tests before any change") and parses it like `run_tests`. Results are cached per project, base commit, command and environment in `data_dir/baselines/`, so a batch of tasks on the same base runs the suite once. The agent gets a `<baseline>` note with the counts and the failing tests, so it knows what was already broken.
2. **Work.** The normal agent loop.
3. **Gate.** When the agent stops calling tools, MPM checks the diff against the base and runs the tests again ("Verification"). `verify.evaluate` compares before and after:

| Verdict | When | Retry? |
|---|---|---|
| `no_changes` | Nothing changed | no |
| `unverified` | No test command | no |
| `passed` | All pass; or tests that failed before now pass and nothing new fails | no |
| `failed` | A test that passed now fails; the suite no longer runs (but did before); or the failing tests are unchanged | yes |
| `infra` | The run was aborted or timed out; or the suite didn't run before either | no (stop with the reason) |

`weakened_tests` adds warnings when test files were deleted or lost more assertions than they gained. They are shown on the task card and the publish preview, for review.

4. **Clean environment.** A pass in the agent's own sandbox can depend on something the agent left there. So MPM commits a snapshot, checks it out in a temporary worktree with its own sandbox and services, runs the setup command and runs the tests again (`cleanroom.py`, `loop._confirm`). Everything temporary is removed afterwards.

| In the clean environment | Result |
|---|---|
| The tests pass | `passed`, marked "Passed in a clean environment" |
| The tests fail twice | `failed`: the agent is told about undeclared dependencies, ignored files and leftover data |
| The tests fail, then pass when repeated | `passed`, with a flaky-test warning |
| Setup fails, and the change touches a dependency file | `failed` |
| Setup fails otherwise, or the environment can't start | `infra` |

If the project has services, a failure in the agent's sandbox isn't final either: its database may hold rows from earlier runs, so the clean run decides.

The project setting **Confirm finished tasks in a clean environment** (`clean_verify`) is automatic by default: it skips projects whose tests didn't run in a new sandbox and that have no setup command.

5. **Proof.** In a clean environment, MPM puts the changed test files on top of the original code and runs the tests. The result never changes the verdict:

| Level | Meaning |
|---|---|
| `proven` | A test fails on the original code and passes with the change, or a test that failed in the baseline now passes |
| `weak` | The new tests can't load on the original code because they use code the change adds |
| `unproven` | No test was added or changed, or the changed tests also pass on the original code |
| `not_applicable` | Only tests or documents changed |
| `unknown` | The check was skipped or didn't finish |

   "Unproven" is normal for a refactor. For a bug fix, it means nothing would catch the bug if it came back.

   Known limit: if the tests run compiled output that only the setup command builds, they still run the fixed code in this step, so a good test can show as "unproven".

6. **Risky changes.** Pattern checks on the diff (`risks.py`) point out lines a person should look at: certificate checks turned off, hard-coded secrets, shell commands and `eval`, unescaped HTML, removed or disabled access checks, skipped tests, install scripts and CI changes. They are warnings on the task card, in the publish preview and in the pull request, also for chat sessions. They never change the verdict, and a secret is never quoted. No warning doesn't mean the change is safe.

7. **Reviewer.** When the tests pass (or the project has no test command), a model with a fresh context checks the change (`reviewer.py`). It gets the ticket, the diff and the test results, and can read the repository. It doesn't see the agent's reasoning or run anything. It marks each requirement of the ticket as met, not met or unclear, and lists defects and changes the ticket did not ask for.

   - A finding must quote code that exists in that file, or it is dropped.
   - An unmet requirement or a high finding sends the task back to the agent **once**. The tests then run again, and so does the reviewer. If the agent disagrees and changes nothing, the card says so.
   - The reviewer can't change the verdict. If it fails, the card says "Not reviewed" and the task goes on.

   It uses the models of the **Reviewer** role (Settings → Models), or the task's own model when that is empty. A different model catches more. Its cost counts towards the task's budget. Turn it off per project in the settings (`review`), or everywhere with `MPM_TASK_REVIEW=false`.

8. **Recovery.** On a retryable failure the gate appends `<verification-failed round=n>`: the reason, the failing tests and the tail of the output, with "don't skip or weaken tests". Then the loop continues, for up to two rounds (`MAX_RECOVERY_ROUNDS`). LLM errors use the gateway's fallback chain; infrastructure failures stop with the reason; the budget cap and step limit still apply.

9. **Evidence file.** When the gate finishes, MPM writes down what the verdict is based on (`evidence.py`). **Download the evidence file** on the task card gives you one JSON document with:

   - the base commit, the changed files and the git tree ID of the tested code
   - the environment: image and image ID, services, network, variable **names** (never values) and the commands
   - every test run in order, including failed rounds, repeats and the run against the original code
   - the proof, the reviewer's answer, the risky changes, and the models, tokens and cost up to that point

   The pull request quotes the tree ID and the file's SHA-256. To check that a branch holds the tested code, compare the tree ID with `git rev-parse HEAD^{tree}`. If the code changed after the verification, the publish preview and the pull request name the files instead.

   The file is a record, not a signature: someone who can edit the pull request can also change the SHA-256 in it. Token-shaped strings are removed, but read the file before you share it, because it contains test names, file paths and the reviewer's remarks.

10. The session ends `idle` with "Verification <verdict>: <reason>". The session card shows the verdict, baseline vs after, the clean environment, the proof, the review, the number of rounds and any warnings. The user reviews the diff and publishes.

## UI

- **Settings → Integrations:** connect, test and disconnect GitHub and Jira.
- **Project → Tasks tab** (next to *New session*): describe a task, or pick GitHub issues or Jira tickets (multi-select), set optional instructions, mode and budget, and start. The queue shows each item's state with a link to its session.
- **Session header:** a `task` tag in the session list; the task card (source, verdict, before/after, warnings); a *Create PR* button that becomes *PR #n*.
- **Delivery drawer:** the publish preview with editable title, description (rendered or raw), commit message and draft toggle; for an existing PR, its review comments with checkboxes and *Ask the agent to address*, and *Push update*.
- **Terminal:** the baseline and verification runs appear as `verify` entries.

## Not yet

- **GitHub App** auth (per-repo installs, short-lived tokens), after PATs.
- **Webhooks** for PR comments and issue labels (polling on demand today).
- An **evaluator subagent** reviewing the diff before delivery, and a **context reset** with handoff for very long tasks (see B8 in the context doc).
- Auto-starting tasks from labelled issues or JQL filters.
