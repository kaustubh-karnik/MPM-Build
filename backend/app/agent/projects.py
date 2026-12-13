"""Projects: register a local repository or clone one; profile it; clean up."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from app.agent import gitops
from app.agent.tools.shell import default_test_command
from app.core.settings import get_mpm_settings
from app.egress.policy import MAX_EXTRA_HOSTS, clean_host

PROJECT_SETTING_KEYS = {
    "setup_command", "test_command", "sandbox_image", "services", "network", "network_hosts", "env", "permission_rules", "instructions",
    "clean_verify", "review", "memory_dir", "memory_suggestions", "max_steps", "task_budget_usd",
}  # fmt: skip
MAX_STEPS_RANGE = (10, 1000)
NETWORK_MODES = ("on", "packages", "off")
_GIT_URL = re.compile(r"^(https?://[^\s]+|ssh://[^\s]+|git@[\w.-]+:[^\s]+)$")


class ProjectError(ValueError):
    pass


def packages_available() -> bool:
    return bool(get_mpm_settings().egress_volume)


def new_project_settings() -> dict[str, Any]:
    """A repository's code runs before anyone has read it, so it starts without the open internet."""
    return {"network": "packages"} if packages_available() else {}


def browse_root() -> Path:
    settings = get_mpm_settings()
    return (settings.projects_dir or Path.home()).resolve()


def browse(rel: str | None) -> dict[str, Any]:
    root = browse_root()
    target = (root / (rel or "")).resolve()
    if target != root and root not in target.parents:
        raise ProjectError("That folder is outside the projects folder.")
    if not target.is_dir():
        raise ProjectError("Folder not found.")
    entries = []
    try:
        children = sorted(target.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise ProjectError(f"Can't open folder: {exc}") from exc
    for child in children:
        if child.name.startswith(".") or not child.is_dir():
            continue
        entries.append({"name": child.name, "path": str(child), "isGitRepo": (child / ".git").exists()})
        if len(entries) >= 500:
            break
    rel_path = "" if target == root else target.relative_to(root).as_posix()
    return {
        "root": str(root),
        "path": rel_path,
        "absolutePath": str(target),
        "parent": None if target == root else ("" if target.parent == root else target.parent.relative_to(root).as_posix()),
        "isGitRepo": (target / ".git").exists(),
        "entries": entries,
        "mounted": get_mpm_settings().projects_dir is not None,
    }


def validate_local(path_text: str, *, init_git: bool = False) -> tuple[Path, str]:
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        path = browse_root() / path
    path = path.resolve()
    if not path.is_dir():
        raise ProjectError(f"Folder not found: {path}")
    workspaces = get_mpm_settings().resolved_workspaces_dir.resolve()
    if path == workspaces or workspaces in path.parents:
        raise ProjectError("That folder is MPM's own workspace area.")
    if not (path / ".git").exists():
        if not init_git:
            raise ProjectError("This folder is not a git repository. MPM needs git to work on a branch; enable 'initialise git'.")
        gitops.git(path, "init", "-q")
    elif not gitops.is_git_repo(path):
        raise ProjectError("Pick the repository's top-level folder.")
    if not gitops.has_commits(path):
        if not init_git:
            raise ProjectError("The repository has no commits yet. Make an initial commit, or enable 'initialise git'.")
        gitops.git(path, "add", "-A")
        gitops.git(path, "commit", "-q", "--allow-empty", "-m", "Initial commit (MPM)")
    branch = gitops.current_branch(path) or "main"
    return path, branch


def _redact_auth(text: str, auth_env: dict[str, str]) -> str:
    header = auth_env.get("GIT_CONFIG_VALUE_0")
    return text.replace(header, "[credentials]") if header else text


def clone_project(url: str, project_id: str, branch: str | None) -> tuple[Path, str]:
    url = url.strip()
    if not _GIT_URL.match(url) or "::" in url:
        raise ProjectError("Use an https:// or ssh git URL (for example https://github.com/owner/repo.git).")
    destination = get_mpm_settings().resolved_workspaces_dir / "repos" / project_id
    if destination.exists():
        shutil.rmtree(destination, ignore_errors=True)
    from app.integrations import store as integrations

    auth_env = integrations.git_env_for(url)
    try:
        gitops.clone(url, destination, branch or None, env=auth_env or None)
    except gitops.GitError as exc:
        shutil.rmtree(destination, ignore_errors=True)
        text = _redact_auth(str(exc), auth_env)
        if "Authentication failed" in text or "could not read Username" in text or "terminal prompts disabled" in text:
            hint = ("The GitHub token was rejected or can't read this repository: check its scopes in Settings → Integrations."
                    if auth_env else "The repository needs credentials. Connect GitHub in Settings → Integrations (for "
                    "GitHub-hosted repos), or clone it into your projects folder and add it as a local folder.")  # fmt: skip
            raise ProjectError(hint) from exc
        if "not found" in text.lower() and branch:
            raise ProjectError(f"Branch {branch!r} not found in the repository.") from exc
        raise ProjectError(text) from exc
    if not gitops.has_commits(destination):
        shutil.rmtree(destination, ignore_errors=True)
        raise ProjectError("The repository is empty.")
    return destination, branch or gitops.current_branch(destination) or "main"


def profile(repo: Path) -> dict[str, Any]:
    """The parts of the v0.1 repo profile the agent uses (full profiles can be large)."""
    from app.retrieval.repo_profiler import profile_repository

    try:
        raw = profile_repository(repo)
    except Exception as exc:  # noqa: BLE001 - a profile is a hint, never a blocker
        return {"services": [], "error": str(exc)[:500]}
    keys = ("name", "root", "language", "frameworks", "test_runner", "package_manager", "test_roots", "entrypoints")
    services = [{k: s.get(k) for k in keys} for s in (raw.get("services") or [])][:20]
    return {
        "services": services,
        "languages": raw.get("languages") or sorted({s.get("language") for s in services if s.get("language")}),
        "composeServices": raw.get("compose_service_names") or raw.get("compose_services") or [],
    }


def clean_settings(raw: dict[str, Any]) -> dict[str, Any]:
    unknown = set(raw) - PROJECT_SETTING_KEYS
    if unknown:
        raise ProjectError(f"Unknown settings: {', '.join(sorted(unknown))}")
    out: dict[str, Any] = {}
    if "memory_dir" in raw and raw["memory_dir"] is not None:
        from app.agent.repo_memory import memory_dir

        value = str(raw["memory_dir"]).strip()
        if value and memory_dir({"memory_dir": value}) != value.strip("/\\"):
            raise ProjectError("memory_dir must be a folder inside the repository (e.g. .mpm).")
        if value:
            out["memory_dir"] = value.strip("/\\")
    if "memory_suggestions" in raw and raw["memory_suggestions"] is not None:
        out["memory_suggestions"] = bool(raw["memory_suggestions"])
    if raw.get("clean_verify") is not None:  # unset: wherever the tests can run without help (see verify.clean_check_skipped)
        out["clean_verify"] = bool(raw["clean_verify"])
    if raw.get("review") is not None:  # unset: on
        out["review"] = bool(raw["review"])
    for key in ("setup_command", "test_command", "sandbox_image", "instructions"):
        if key in raw and raw[key] is not None:
            value = str(raw[key]).strip()
            if value:
                out[key] = value[:20000] if key == "instructions" else value[:2000]
    if "max_steps" in raw and raw["max_steps"] not in (None, ""):
        try:
            steps = int(raw["max_steps"])
        except (TypeError, ValueError) as exc:
            raise ProjectError("max_steps must be a whole number.") from exc
        low, high = MAX_STEPS_RANGE
        if not low <= steps <= high:
            raise ProjectError(f"max_steps must be between {low} and {high}.")
        out["max_steps"] = steps
    if "task_budget_usd" in raw and raw["task_budget_usd"] not in (None, ""):
        try:
            budget = float(raw["task_budget_usd"])
        except (TypeError, ValueError) as exc:
            raise ProjectError("task_budget_usd must be a number.") from exc
        if budget < 0:
            raise ProjectError("task_budget_usd can't be negative.")
        out["task_budget_usd"] = budget  # 0 = no limit
    if "network" in raw and raw["network"] is not None:
        if raw["network"] not in NETWORK_MODES:
            raise ProjectError("network must be 'on', 'packages' or 'off'.")
        if raw["network"] == "packages" and not packages_available():
            raise ProjectError("Limiting the network to package sites needs MPM's Docker Compose setup.")
        out["network"] = raw["network"]
    if raw.get("network_hosts"):
        if not isinstance(raw["network_hosts"], list) or len(raw["network_hosts"]) > MAX_EXTRA_HOSTS:
            raise ProjectError(f"network_hosts must be a list of at most {MAX_EXTRA_HOSTS} host names.")
        try:
            out["network_hosts"] = list(dict.fromkeys(clean_host(h) for h in raw["network_hosts"]))
        except ValueError as exc:
            raise ProjectError(str(exc)) from exc
    if raw.get("services"):
        from app.agent.services import ServiceConfigError, clean_services

        try:
            out["services"] = clean_services(raw["services"])
        except ServiceConfigError as exc:
            raise ProjectError(str(exc)) from exc
    if raw.get("env"):
        if not isinstance(raw["env"], dict):
            raise ProjectError("env must be an object of NAME: value.")
        from app.agent.sandbox import _looks_secret

        env = {}
        for name, value in raw["env"].items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(name)):
                raise ProjectError(f"Invalid variable name: {name}")
            if _looks_secret(str(name)):
                raise ProjectError(f"{name} looks like a secret. Secrets can't be passed to the sandbox.")
            env[str(name)] = str(value)
        out["env"] = env
    if raw.get("permission_rules"):
        rules = []
        for rule in raw["permission_rules"]:
            if not isinstance(rule, dict) or rule.get("action") not in ("allow", "deny") or not rule.get("tool"):
                raise ProjectError("Each rule needs tool, pattern and action (allow or deny).")
            clean = {"tool": str(rule["tool"]), "pattern": str(rule.get("pattern") or "*"), "action": rule["action"]}
            if rule.get("match") == "exact":
                clean["match"] = "exact"
            rules.append(clean)
        out["permission_rules"] = rules
    return out


def detected_test_command(profile_data: dict, settings: dict) -> str | None:
    return default_test_command(profile_data, {k: v for k, v in settings.items() if k != "test_command"})
