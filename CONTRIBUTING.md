# Contributing

Thanks for helping. Bug reports, fixes, documentation and new provider presets are all welcome. For anything large, open an issue first, so that nobody builds something that doesn't fit.

- **Found a vulnerability?** Don't open an issue. See [SECURITY.md](SECURITY.md).
- **Want to know how it works?** Start with [ARCHITECTURE.md](ARCHITECTURE.md).
- Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).

## Set up

You need Python 3.12, Node 24 and git. Docker is needed only to run the whole stack and the checks that use it.

```bash
make install-backend-venv     # backend/.venv with the development tools
make install-frontend
make run-all                  # API on :8000, web on :3000
```

This runs without Docker, with SQLite and no job queue. The agent's commands then run **directly on your machine, without isolation**, so only use repositories you trust. For the real setup, with sandboxes, use `make env` and `make up`.

## Before you open a pull request

```bash
make test        # backend tests; no Docker, network or API key needed
make lint        # ruff, tsc and eslint
make eval        # the agent on small repositories with a scripted model; fails if it needs more steps or tokens
```

[CI](.github/workflows/ci.yml) runs these too, then builds the images and runs the checks in [backend/tests/smoke](backend/tests/smoke) against real Docker. If you change the sandbox, its services, the Docker gate or the network proxy, run the matching one on your machine:

```bash
docker compose up -d --build
docker compose exec -T worker python - < backend/tests/smoke/gate_smoke.py
```

Good changes here usually have these things in common:

- **One topic per pull request**, with a description of the problem and how you checked the fix.
- **A test that fails without the change.** MPM asks this of its own agent, too.
- **Errors that tell people what to do.** "Set MPM_SETUP_TOKEN in .env" is better than "forbidden".
- **Documentation in the same pull request** when behaviour or settings change, including `.env.example` for a new `MPM_*` variable, and a line in [CHANGELOG.md](CHANGELOG.md).

Python versions are locked. To add or change a dependency, edit `backend/requirements.in` (or `requirements-dev.in`), run `make lock`, and commit both files. `make lock UPGRADE=1` moves everything to its newest version.

Some areas need extra care:

| If you change | Keep in mind |
|---|---|
| What MPM asks Docker for (`agent/sandbox.py`, `agent/services.py`) | The gate refuses whatever it doesn't know. Extend `dockergate/policy.py` with it, and keep the rule as narrow as the need |
| `dockergate/`, `egress/`, `auth/` | These are security boundaries. Add tests for what must be refused, not only for what must work |
| `db/models.py` | Add an Alembic migration in `backend/migrations/versions`. It has to work on Postgres and SQLite |
| Prompts and tools | Run `make eval`, and say in the pull request whether you tried a real model |
| The sandbox's mounts | Raise `SANDBOX_LAYOUT`, so existing sandboxes are replaced |

Maintainers: [docs/releasing.md](docs/releasing.md) explains how a version is published.

## Code written with AI tools

It is welcome, and held to the same standard as any other code. Read and understand every line before you submit it, and be ready to explain it in review.

## License

MPM is licensed under the [Apache License 2.0](LICENSE). As its section 5 says, what you contribute is under the same license unless you state otherwise. Only submit code you have the right to contribute.
