"""Bootstrap settings for MPM v2.

Only infrastructure values live here: database, Redis, data dir, master key, cookies, CORS.
Everything a user configures (LLM providers, GitHub, MCP servers, ...) is stored
in the database, encrypted where it is secret, and edited from the UI.
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _is_local(address: str | None) -> bool:
    """True for this machine only ("localhost", "127.0.0.1:3000"). Empty counts as local: nothing is configured."""
    if not address or not address.strip():
        return True
    address = address.strip()
    host = urlsplit(address if "//" in address else f"//{address}").hostname or address
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class MpmSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MPM_",
        env_file=str(PROJECT_ROOT / ".env"),
        extra="ignore",
    )

    # Where MPM keeps its own state (SQLite db in lite mode, generated master key, caches).
    data_dir: Path = Field(default=PROJECT_ROOT / ".mpm-data")

    # SQLAlchemy URL. Defaults to SQLite inside data_dir; compose sets a Postgres URL.
    database_url: str | None = None

    # Redis is optional in local dev; required for the worker/queue in compose.
    redis_url: str | None = None

    # Fernet key used to encrypt stored secrets. Generated into data_dir if absent.
    master_key: str | None = None

    # Run Alembic migrations on API startup.
    auto_migrate: bool = True

    # Auth/session cookie behaviour.
    session_cookie_name: str = "mpm_session"
    session_ttl_hours: int = 24 * 7
    cookie_secure: bool = False
    # Code the first-run page asks for, so only the person who installed MPM can create the admin account.
    setup_token: str | None = None
    # Proxies whose X-Forwarded-For is believed: IPs, CIDR ranges or host names, comma-separated.
    trusted_proxies: str = ""

    # Browser origins allowed to call the API directly. With the Next.js proxy
    # (default setup) the browser talks same-origin and CORS is not involved.
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Container path where the host's projects folder is mounted (MPM_HOST_PROJECTS_DIR).
    projects_dir: Path | None = None

    # Cloned repos and agent worktrees. Kept apart from data_dir (which holds the master
    # key) because sandboxes mount this folder. Defaults to data_dir/workspaces.
    workspaces_dir: Path | None = None

    # Where agent commands run: "docker" (one container per session), "local"
    # (subprocess on this machine, no isolation), or "auto" (docker if reachable).
    sandbox_driver: str = "auto"
    # Allow "local" even when other people can reach this MPM.
    allow_unsandboxed: bool = False
    sandbox_image: str = "mpm-sandbox:latest"
    # Docker Engine API, e.g. tcp://docker-gate:2375 or unix:///var/run/docker.sock.
    docker_host: str | None = None
    # Docker volume holding workspaces_dir, and the host folder behind projects_dir, so
    # sandbox containers can mount the same files at the same paths.
    sandbox_workspaces_volume: str | None = None
    host_projects_dir: str | None = None
    # Docker network of sandboxes that have internet access. Compose sets one where containers can't reach
    # each other; on Docker's default "bridge" a session could open another session's database.
    sandbox_network: str = "bridge"
    # For projects limited to package sites (app/egress): the volume with the proxy's socket, and the image relays
    # run from. Compose sets the volume; without it the setting isn't available.
    egress_volume: str | None = None
    egress_image: str = "mpm-api:local"
    sandbox_cpus: float = 2.0
    sandbox_memory_mb: int = 4096
    # Stop a session's sandbox after this many idle minutes (0: never). A stopped sandbox keeps
    # what was installed in it and starts again on the session's next command.
    sandbox_idle_minutes: int = 10
    # Agent sessions that run at the same time; more wait in the queue. Each can use sandbox_memory_mb.
    max_concurrent_runs: int = Field(default=8, ge=1, le=100)
    # After a session goes idle, ask the fast model for lessons worth saving in the repo's memory file.
    memory_reflection: bool = True
    # After a task's tests pass, a second model call with a fresh context checks the change against the ticket.
    task_review: bool = True
    # The address people use to open MPM (e.g. https://mpm.example.com); used for links in pull requests.
    public_url: str | None = None
    # Set for compose (ports and the caddy profile); read here only to tell whether others can reach this MPM.
    domain: str | None = None
    web_bind: str | None = None
    api_bind: str | None = None

    @property
    def is_public(self) -> bool:
        """Other machines can reach this MPM, as far as its settings show."""
        return not all(_is_local(a) for a in (self.public_url, self.domain, self.web_bind, self.api_bind))

    @property
    def resolved_workspaces_dir(self) -> Path:
        path = self.workspaces_dir or (self.data_dir / "workspaces")
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'mpm.db').as_posix()}"

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]


@lru_cache(maxsize=1)
def get_mpm_settings() -> MpmSettings:
    settings = MpmSettings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings


def reset_mpm_settings_cache() -> None:
    """Used by tests to pick up changed environment variables."""
    get_mpm_settings.cache_clear()
