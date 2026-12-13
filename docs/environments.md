# Project environments

Tests are only useful evidence when they run in an environment like the one your project needs. Everything here is set per project in **Project settings**.

## Services: databases and caches

Add the services your tests need. They start next to every sandbox of the project, and MPM waits until they are healthy before it runs the setup command.

| Image | Variables set for your tests |
|---|---|
| `postgres:*` | `DATABASE_URL`, `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE` |
| `mysql:*`, `mariadb:*` | `DATABASE_URL` |
| `redis:*` | `REDIS_URL` |
| `mongo:*` | `MONGODB_URI`, `MONGO_URL` |
| anything else | none; give its port |

- Tests can connect to `localhost`, or to the service's name as in Docker Compose (`postgres:5432`).
- A variable you set yourself in **Environment variables** wins over the generated one.
- If your settings file expects certain credentials, set them on the service, for example `POSTGRES_USER=shop`, `POSTGRES_PASSWORD=shop` and `POSTGRES_DB=shop_test`.
- Run migrations in the setup command: `npm ci && npx prisma migrate deploy`.

Each session has its own services, which no other session can reach. Their data lasts as long as the session. Use throwaway passwords: anything the agent runs can read them.

Limits: 4 services per project, 512 MB each unless you change it, 4 GB together. All services of a project share one network with the sandbox, so two of them can't use the same port.

After a task's tests pass, MPM checks them again in a [second, clean environment](delivery-and-tasks.md#baseline-and-verification-gate) with its own services. While that runs, a session can use twice the memory, and the setup command runs again. You can turn it off in the project settings.

## Your own sandbox image

The default image has Python, Node 20 and Go. For anything else, set **Sandbox image** to an image with your toolchain. MPM downloads it if this machine doesn't have it.

The image needs `bash`, `git` and `setsid` (in the `util-linux` package), and must work as user ID 1000. MPM checks this and tells you what is missing. Its `ENTRYPOINT` is ignored.

```dockerfile
FROM maven:3.9-eclipse-temurin-21
RUN apt-get update && apt-get install -y git util-linux && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 1000 dev || true
```

## When something changes

Changing the image, services, variables, network or setup command replaces a session's sandbox at the start of its next run, including the data in its services. The code is not affected. Test results cached for the old environment are not reused.

## When it doesn't start

The run stops before the first model call, so it costs nothing, and the message contains the service's last log lines. A task gets the verdict `infra`: the environment failed, not the agent's change.

| Message | Usual cause |
|---|---|
| `it stopped with exit code …` | A wrong variable; see the log lines |
| `needs more than … MB of memory` | Raise the service's memory limit |
| `its health check fails` | The check command is wrong for this image, or the service needs longer than 2 minutes |
| `isn't published for this machine's processor type` | An Intel-only image on an ARM machine, or the reverse |
| `can't be used: it has no …` | Add the listed tools to your image |
| Download fails for a private image | Run `docker pull` for it on the host first: MPM has no registry login |
