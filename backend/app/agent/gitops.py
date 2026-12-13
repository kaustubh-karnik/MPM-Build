"""Git plumbing for agent sessions.

Every session works in its own `git worktree` on its own branch, so the user's checkout
(and its current branch) is never touched. Snapshots of the worktree are taken with a
throwaway index file (GIT_INDEX_FILE), so neither the user's nor the worktree's real
index changes and untracked files are included.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

GIT_TIMEOUT_SECONDS = 120
CLONE_TIMEOUT_SECONDS = 900


class GitError(RuntimeError):
    pass


def _git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",  # never hang waiting for credentials
            "GIT_ASKPASS": "",
            "GIT_AUTHOR_NAME": env.get("GIT_AUTHOR_NAME", "MPM Agent"),
            "GIT_AUTHOR_EMAIL": env.get("GIT_AUTHOR_EMAIL", "mpm-agent@localhost"),
            "GIT_COMMITTER_NAME": env.get("GIT_COMMITTER_NAME", "MPM Agent"),
            "GIT_COMMITTER_EMAIL": env.get("GIT_COMMITTER_EMAIL", "mpm-agent@localhost"),
        }
    )
    if extra:
        env.update(extra)
    return env


# ---------------------------------------------------------------- hardening
#
# Agent commands (in the sandbox) can write anything inside a session worktree, and the
# worker runs git there afterwards. So the worker's git must not run code the worktree
# controls: hooks and fsmonitor are switched off on every call, and for a session worktree
# the git directory comes from a link file in the worker's private data dir (written when
# the worktree was created), never from the worktree's own `.git` file. The repository's
# config, which could define filters or other programs, is mounted read-only in sandboxes.


def _no_hooks_dir() -> str:
    path = Path(tempfile.gettempdir()) / "mpm-git-no-hooks"
    path.mkdir(exist_ok=True)
    return str(path)


def _hardening_args() -> list[str]:
    # An empty core.fsmonitor disables it on every git version (newer ones read it as false).
    return ["-c", f"core.hooksPath={_no_hooks_dir()}", "-c", "core.fsmonitor=", "-c", "core.quotepath=off"]


def _links_dir() -> Path:
    from app.core.settings import get_mpm_settings

    return get_mpm_settings().data_dir / "git-links"


def _link_file(worktree: Path | str) -> Path:
    key = hashlib.sha1(str(Path(worktree).resolve()).encode("utf-8")).hexdigest()[:24]
    return _links_dir() / f"{key}.json"


def register_worktree(worktree: Path) -> str:
    """Remember the worktree's git dir (read now, while it can't have been tampered with)."""
    git_dir = git(worktree, "rev-parse", "--absolute-git-dir").strip()
    link = _link_file(worktree)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.write_text(json.dumps({"worktree": str(Path(worktree).resolve()), "git_dir": git_dir}), encoding="utf-8")
    return git_dir


def unregister_worktree(worktree: Path) -> None:
    try:
        _link_file(worktree).unlink()
    except OSError:
        pass


def trusted_git_dir(worktree: Path | str) -> str | None:
    try:
        data = json.loads(_link_file(worktree).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("git_dir")


def _trusted_env(cwd: Path | str) -> dict[str, str] | None:
    git_dir = trusted_git_dir(cwd)
    if not git_dir:
        return None
    worktree = Path(cwd)
    _heal_git_link(worktree, git_dir)
    return {"GIT_DIR": git_dir, "GIT_WORK_TREE": str(worktree.resolve())}


def _heal_git_link(worktree: Path, git_dir: str) -> None:
    """Put back a `.git` file that something in the worktree rewrote (git in the sandbox uses it)."""
    dot_git = worktree / ".git"
    try:
        text = dot_git.read_text(encoding="utf-8").strip() if dot_git.is_file() else ""
    except OSError:
        text = ""
    current = text[len("gitdir:") :].strip() if text.startswith("gitdir:") else ""
    try:
        same = bool(current) and Path(current).resolve() == Path(git_dir).resolve()
    except OSError:
        same = False
    if not same:
        log.warning("worktree %s: .git link was changed; restoring it", worktree)
        if dot_git.is_dir() and not dot_git.is_symlink():
            shutil.rmtree(dot_git, ignore_errors=True)
        elif dot_git.exists() or dot_git.is_symlink():
            dot_git.unlink()
        dot_git.write_text(f"gitdir: {Path(git_dir).as_posix()}\n", encoding="utf-8")


def git(
    cwd: Path | str,
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = True,
    timeout: int = GIT_TIMEOUT_SECONDS,
    input_text: str | None = None,
) -> str:
    trusted = _trusted_env(cwd)
    try:
        completed = subprocess.run(
            ["git", *_hardening_args(), *args],
            cwd=str(cwd),
            env=_git_env({**(trusted or {}), **(env or {})}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            input=input_text,
        )
    except FileNotFoundError as exc:
        raise GitError("git is not installed on this machine.") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} timed out after {timeout}s") from exc
    if check and completed.returncode != 0:
        message = (completed.stderr or completed.stdout).strip()
        raise GitError(f"git {' '.join(args[:2])} failed: {message[:2000]}")
    return completed.stdout


# ---------------------------------------------------------------- repositories


def is_git_repo(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        top = git(path, "rev-parse", "--show-toplevel").strip()
    except GitError:
        return False
    return Path(top).resolve() == path.resolve()


def current_branch(repo: Path) -> str | None:
    name = git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False).strip()
    return None if not name or name == "HEAD" else name


def head_commit(repo: Path, ref: str = "HEAD") -> str:
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()


def git_common_dir(repo: Path) -> str:
    """Absolute path of the repository's shared git directory (normally <repo>/.git)."""
    path = Path(git(repo, "rev-parse", "--git-common-dir").strip())
    return str(path if path.is_absolute() else (Path(repo) / path).resolve())


def has_commits(repo: Path) -> bool:
    return bool(git(repo, "rev-parse", "--verify", "HEAD", check=False).strip())


def remote_url(repo: Path) -> str | None:
    return git(repo, "remote", "get-url", "origin", check=False).strip() or None


def branch_exists(repo: Path, branch: str) -> bool:
    return bool(git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).strip())


def clone(url: str, destination: Path, branch: str | None = None, env: dict[str, str] | None = None) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    args = ["clone", "--recurse-submodules"]
    if branch:
        args += ["--branch", branch]
    args += ["--", url, str(destination)]
    git(destination.parent, *args, env=env, timeout=CLONE_TIMEOUT_SECONDS)


# ---------------------------------------------------------------- worktrees


_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str, max_length: int = 32) -> str:
    slug = _SLUG_RE.sub("-", text.lower()).strip("-")
    return (slug[:max_length].rstrip("-")) or "session"


def create_worktree(repo: Path, worktree: Path, branch: str, base_ref: str) -> str:
    """Create `worktree` on a new `branch` from `base_ref`. Returns the base commit."""
    base = head_commit(repo, base_ref)
    if branch_exists(repo, branch):
        raise GitError(f"Branch {branch} already exists.")
    worktree.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-b", branch, str(worktree), base)
    register_worktree(worktree)
    return base


def add_detached_worktree(repo: Path, worktree: Path, commit: str) -> None:
    """Check `commit` out in a temporary worktree, without a branch."""
    worktree.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "--detach", str(worktree), commit)
    register_worktree(worktree)


def remove_worktree(repo: Path, worktree: Path, *, delete_branch: str | None = None) -> None:
    unregister_worktree(worktree)
    git(repo, "worktree", "remove", "--force", str(worktree), check=False)
    if worktree.exists():
        shutil.rmtree(worktree, ignore_errors=True)
    git(repo, "worktree", "prune", check=False)
    if delete_branch:
        git(repo, "branch", "-D", delete_branch, check=False)


# ---------------------------------------------------------------- snapshots & diffs


def _with_temp_index(worktree: Path, fn):
    handle, index_path = tempfile.mkstemp(prefix="mpm-index-")
    os.close(handle)
    os.unlink(index_path)  # git wants to create it itself
    try:
        return fn({"GIT_INDEX_FILE": index_path})
    finally:
        for candidate in (index_path, index_path + ".lock"):
            try:
                os.unlink(candidate)
            except OSError:
                pass


def snapshot_tree(worktree: Path) -> str:
    """Tree object of the current worktree (tracked + untracked, minus ignored files)."""

    def run(env):
        if has_commits(worktree):
            git(worktree, "read-tree", "HEAD", env=env)
        git(worktree, "add", "-A", env=env)
        return git(worktree, "write-tree", env=env).strip()

    return _with_temp_index(worktree, run)


@dataclass
class DiffHunk:
    header: str
    lines: list[str]


@dataclass
class FileDiff:
    path: str
    old_path: str | None
    status: str  # added | deleted | modified | renamed | binary
    additions: int = 0
    deletions: int = 0
    hunks: list[DiffHunk] = field(default_factory=list)
    header: list[str] = field(default_factory=list)  # "diff --git" .. "+++" lines, for re-building patches


def diff_text(worktree: Path, base: str, tree: str | None = None, paths: list[str] | None = None) -> str:
    tree = tree or snapshot_tree(worktree)
    args = ["diff", "--no-color", "--find-renames", base, tree]
    if paths:
        args += ["--", *paths]
    return git(worktree, *args)


def changed_paths(worktree: Path, base: str, tree: str | None = None) -> list[str]:
    tree = tree or snapshot_tree(worktree)
    out = git(worktree, "diff", "--name-only", "--find-renames", base, tree)
    return [line for line in out.splitlines() if line]


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")


def parse_diff(text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    in_header = False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            match = re.match(r"diff --git a/(.*) b/(.*)$", line)
            old, new = (match.group(1), match.group(2)) if match else ("", "")
            current = FileDiff(path=new, old_path=old if old != new else None, status="modified", header=[line])
            files.append(current)
            in_header = True
            continue
        if current is None:
            continue
        if in_header:
            if line.startswith("@@"):
                in_header = False
            else:
                current.header.append(line)
                if line.startswith("new file mode"):
                    current.status = "added"
                elif line.startswith("deleted file mode"):
                    current.status = "deleted"
                elif line.startswith("rename from"):
                    current.status = "renamed"
                elif line.startswith("Binary files"):
                    current.status = "binary"
                continue
        if _HUNK_RE.match(line):
            current.hunks.append(DiffHunk(header=line, lines=[]))
        elif current.hunks:
            current.hunks[-1].lines.append(line)
            if line.startswith("+"):
                current.additions += 1
            elif line.startswith("-"):
                current.deletions += 1
    return files


def revert_change(worktree: Path, base: str, path: str, hunk_index: int | None = None) -> None:
    """Undo the session's change to `path` (one hunk, or the whole file) back to `base`."""
    files = [f for f in parse_diff(diff_text(worktree, base, paths=[path])) if f.path == path]
    if not files:
        raise GitError(f"{path} has no changes.")
    diff = files[0]
    if hunk_index is None or diff.status in ("added", "deleted", "binary", "renamed"):
        _restore_whole_file(worktree, base, diff)
        return
    if not 0 <= hunk_index < len(diff.hunks):
        raise GitError("That change no longer exists; refresh the diff.")
    hunk = diff.hunks[hunk_index]
    patch = "\n".join([*diff.header, hunk.header, *hunk.lines]) + "\n"
    git(worktree, "apply", "--reverse", "--recount", "--whitespace=nowarn", "-", input_text=patch)


def _restore_whole_file(worktree: Path, base: str, diff: FileDiff) -> None:
    target = worktree / diff.path
    if diff.status == "added":
        if target.exists():
            target.unlink()
        return
    source_path = diff.old_path or diff.path
    if diff.status == "renamed" and target.exists():
        target.unlink()
    git(worktree, "restore", f"--source={base}", "--worktree", "--", source_path)


# ---------------------------------------------------------------- checkpoints


def checkpoint_ref(session_id: str, number: int) -> str:
    return f"refs/mpm/checkpoints/{session_id}/{number}"


def snapshot_commit(worktree: Path) -> str:
    """A commit of the worktree as it is now. Nothing refers to it, so git removes it some weeks later."""
    tree = snapshot_tree(worktree)
    return git(worktree, "commit-tree", tree, "-p", head_commit(worktree), "-m", "mpm verification snapshot").strip()


def restore_paths(worktree: Path, base: str, files: list[FileDiff]) -> None:
    """Put these files back to how they were in `base`; files that didn't exist then are removed."""
    root = worktree.resolve()
    for f in files:
        if f.status in ("added", "renamed") or (f.status == "binary" and not _exists_in(worktree, base, f.path)):
            target = root / f.path
            parent = target.parent.resolve()  # never follow a symlink the change added out of the worktree
            if (parent == root or root in parent.parents) and (target.is_symlink() or target.is_file()):
                target.unlink()
    old = [f.old_path or f.path for f in files if f.status != "added"]
    old = [p for p in old if _exists_in(worktree, base, p)]
    if old:
        git(worktree, "restore", f"--source={base}", "--worktree", "--", *old)


def _exists_in(worktree: Path, ref: str, path: str) -> bool:
    return bool(git(worktree, "ls-tree", ref, "--", path, check=False).strip())


def create_checkpoint(worktree: Path, session_id: str, number: int, label: str) -> tuple[str, str, str]:
    """Commit object for the worktree state, parented on HEAD, kept alive by a ref.

    Returns (commit_sha, tree_sha, head_sha). The branch itself does not move.
    """
    tree = snapshot_tree(worktree)
    head = head_commit(worktree)
    commit = git(worktree, "commit-tree", tree, "-p", head, "-m", f"mpm checkpoint {number}: {label[:200]}").strip()
    git(worktree, "update-ref", checkpoint_ref(session_id, number), commit)
    return commit, tree, head


def restore_checkpoint(worktree: Path, commit_sha: str, head_sha: str) -> None:
    """Make the worktree match a checkpoint: changed files restored, files added later removed.

    Ignored files (node_modules, .venv, build output) are left alone.
    """

    def run(env):
        current = None
        if has_commits(worktree):
            git(worktree, "read-tree", "HEAD", env=env)
        git(worktree, "add", "-A", env=env)
        current = git(worktree, "write-tree", env=env).strip()
        # Two-tree merge from the current snapshot to the target updates and deletes files.
        git(worktree, "read-tree", "-m", "-u", current, f"{commit_sha}^{{tree}}", env=env)

    _with_temp_index(worktree, run)
    if head_commit(worktree) != head_sha:
        git(worktree, "reset", "--soft", head_sha)
    git(worktree, "reset", "-q")  # real index back to HEAD; worktree untouched


def delete_checkpoint_refs(repo: Path, session_id: str) -> None:
    refs = git(repo, "for-each-ref", "--format=%(refname)", f"refs/mpm/checkpoints/{session_id}/", check=False)
    for ref in refs.splitlines():
        git(repo, "update-ref", "-d", ref, check=False)
