# Security policy

## Report a vulnerability

Please report it privately, not in a public issue: use the [private report form](../../security/advisories/new) (the repository's **Security** tab → **Report a vulnerability**).

Include what an attacker needs, what they gain, the steps to reproduce it, and the version or commit. Remove real keys, tokens and private code from logs.

MPM is a small project. We aim to answer within a week and will tell you when a fix is planned. We publish an advisory with the fix and credit you, unless you'd rather stay anonymous. Please give us a reasonable time to fix it before you write about it.

## Supported versions

Fixes go into the latest release and the `main` branch. Older versions don't get separate fixes, so please upgrade.

## What MPM protects, and what it doesn't

**MPM is for people and repositories you trust.** An install has one account, the admin. Whoever signs in with it, or holds one of its API tokens, controls every project and setting. Sandboxes are Docker containers, which share the host's kernel, so a kernel or Docker vulnerability can break out of one. Don't offer an install to strangers as a service for running code.

Within that limit, these are the boundaries MPM is meant to hold. Breaking one is a vulnerability:

| Boundary | What must not be possible |
|---|---|
| Sandbox | Code in a sandbox reads or changes files outside its worktree, reaches another session, MPM's database or its Docker gate, or gets root |
| Restricted network | A sandbox limited to package sites connects to any other site |
| Docker gate | The api or worker gets Docker to do something other than run this install's sandboxes |
| Secrets | Stored keys or tokens appear in an API answer, a prompt, a log, the sandbox or a pull request |
| Login | Using MPM without signing in, or claiming a new install without its setup code |
| Publishing | Something is pushed or a pull request is opened without a person asking for it |

These are known limits, not vulnerabilities:

- **A misled agent.** Text in a repository, ticket or web page can influence the model. The sandbox, the restricted network and your review of the diff limit what follows from that. Read a change before you merge it.
- **Approvals are a convenience.** Running tests already runs code the agent wrote. The sandbox is the boundary, not the approval prompt.
- **Package sites accept uploads.** The restricted network stops code from going to a site of the attacker's choice, but someone can publish a package that contains it.
- **`network: on` is the open internet,** including your local network. Projects added before the restricted network existed keep this setting.
- **No Docker, no isolation.** `MPM_SANDBOX_DRIVER=local` runs commands directly on the machine. It is for development.
- **The evidence file is a record, not a signature.** Anyone who can change it can also change its digest.
- **Docker follows symlinks in the projects folder** when a container starts. The gate checks for them just before, which leaves a window of milliseconds; see [ARCHITECTURE.md](ARCHITECTURE.md#5-security-boundaries).

## Running MPM safely

- Keep it on localhost, or put it behind HTTPS with `MPM_COOKIE_SECURE=true`. The [README](README.md#-configuration) lists the settings.
- Set `MPM_PUBLIC_URL` when others can reach it: MPM then refuses to run without a setup code or without a sandbox.
- Give MPM a fine-grained GitHub token for only the repositories it works on.
- Back up `MPM_MASTER_KEY` apart from the database. Together they reveal every stored key; without it the stored keys are lost.
- Use throwaway passwords for test services. Everything in a sandbox can read them.
