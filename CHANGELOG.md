# Changelog

Notable changes to MPM. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/). Before 1.0, a minor version can contain breaking changes; they are listed under **Upgrading**.

## [0.2.0] - 2026-12-13

The first version meant for others to install.

### Added

- **Services for tests.** Postgres, MySQL, MariaDB, Redis, MongoDB or any image run next to each session's sandbox. Missing images are downloaded.
- **Clean-environment check.** After a task's tests pass, they run again in a fresh checkout and sandbox. This catches dependencies that were installed but never declared.
- **Proof of the fix.** The task's new tests also run against the original code, to show whether they catch the bug.
- **Independent reviewer.** A second model call with a fresh context checks the change against the ticket and can send it back once.
- **Risky-change warnings** for things like disabled TLS checks, hard-coded secrets and edited CI workflows.
- **Evidence file** for each task, with the commands, results, models and cost. The pull request quotes its digest.
- **Idle sandboxes are stopped** after 10 minutes and start again when needed. `MPM_SANDBOX_IDLE_MINUTES` changes this.
- **`MPM_MAX_CONCURRENT_RUNS`** sets how many sessions run at once.
- **Ready-made images** for amd64 and arm64, so that a release installs without building: `make install`.

### Security

- **Docker gate.** MPM's own gate replaces the general Docker socket proxy. It accepts only the requests MPM needs and only touches this install's containers.
- **Restricted network.** New projects can reach package registries and the sites you add, and nothing else.
- **Setup code.** Creating the first admin account needs `MPM_SETUP_TOKEN`, which `make env` generates.
- **Sign-in limits** can no longer be avoided with a made-up `X-Forwarded-For` header, and they survive a restart.
- **Approvals.** "Always allow" covers that exact command only. Before, some chained commands could run without asking.
- **Next.js 16.** Version 14 has known vulnerabilities, some critical, that are no longer fixed there. The web image also moves from Node 20, which no longer gets security fixes, to 24.
- **Locked Python dependencies.** Images install exact versions and check their hashes.
- **No silent loss of isolation.** An MPM that others can reach refuses to run commands without a sandbox.

### Fixed

- Sessions waiting in the queue were stuck forever if Redis restarted.
- A queued task could start twice.
- Two installs on one machine removed each other's sandboxes.
- Token counts for Gemini were zero or too low.
- The first `docker compose up --build` could fail on Docker Desktop.

### Upgrading

From a version before this one:

1. Back up the database and `MPM_MASTER_KEY`.
2. Run `make env` to add the new setting to `.env`. Values you have set are kept.
3. Run `make up`. It also removes the old `socket-proxy` container. If you use `docker compose` directly, add `--remove-orphans`, because the old proxy still has full access to Docker.
4. The default sandbox image now has Node 22 instead of 20. A project that needs another version can set its own image.
5. Existing projects keep the open internet. Change **Network in sandbox** to **Package sites only** in their settings.

Sandboxes made by the old version are replaced on the next run, and the setup command runs again. Code and sessions are not affected.

## 0.1

A LangGraph pipeline that turned Jira tickets into patches through a fixed chain of agents. MPM was rebuilt since then; none of 0.1's setup carries over.
