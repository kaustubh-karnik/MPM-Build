import subprocess
from pathlib import Path

import pytest

from app.agent import gitops


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    (path / "app.py").write_text("def total(a, b):\n    return a - b\n\n\ndef other():\n    return 1\n", encoding="utf-8")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    (path / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    gitops.git(path, "add", "-A")
    gitops.git(path, "commit", "-q", "-m", "init")
    return path


@pytest.fixture()
def repo(tmp_path):
    return _init_repo(tmp_path / "repo")


def test_worktree_isolated_from_user_checkout(repo, tmp_path):
    worktree = tmp_path / "wt"
    base = gitops.create_worktree(repo, worktree, "mpm/fix-1", "main")
    assert base == gitops.head_commit(repo)
    assert gitops.current_branch(repo) == "main"
    assert gitops.current_branch(worktree) == "mpm/fix-1"
    (worktree / "app.py").write_text("changed\n", encoding="utf-8")
    assert (repo / "app.py").read_text(encoding="utf-8").startswith("def total")
    gitops.remove_worktree(repo, worktree, delete_branch="mpm/fix-1")
    assert not worktree.exists()
    assert not gitops.branch_exists(repo, "mpm/fix-1")


def test_diff_includes_untracked_and_skips_ignored(repo, tmp_path):
    worktree = tmp_path / "wt"
    base = gitops.create_worktree(repo, worktree, "mpm/a", "main")
    (worktree / "app.py").write_text(
        "def total(a, b):\n    return a + b\n\n\ndef other():\n    return 1\n", encoding="utf-8"
    )
    (worktree / "new.txt").write_text("new\n", encoding="utf-8")
    (worktree / "node_modules").mkdir()
    (worktree / "node_modules" / "x.js").write_text("x", encoding="utf-8")
    (worktree / "README.md").unlink()
    files = {f.path: f for f in gitops.parse_diff(gitops.diff_text(worktree, base))}
    assert set(files) == {"app.py", "new.txt", "README.md"}
    assert files["new.txt"].status == "added"
    assert files["README.md"].status == "deleted"
    assert files["app.py"].additions == 1 and files["app.py"].deletions == 1
    # The worktree's real index was not touched.
    assert gitops.git(worktree, "diff", "--cached", "--name-only").strip() == ""


def test_revert_single_hunk(repo, tmp_path):
    worktree = tmp_path / "wt"
    base = gitops.create_worktree(repo, worktree, "mpm/b", "main")
    lines = [f"line {i}\n" for i in range(40)]
    (worktree / "big.txt").write_text("".join(lines), encoding="utf-8")
    gitops.git(worktree, "add", "-A")
    gitops.git(worktree, "commit", "-q", "-m", "big")
    base = gitops.head_commit(worktree)
    lines[2] = "CHANGED 2\n"
    lines[35] = "CHANGED 35\n"
    (worktree / "big.txt").write_text("".join(lines), encoding="utf-8")
    diff = gitops.parse_diff(gitops.diff_text(worktree, base))[0]
    assert len(diff.hunks) == 2
    gitops.revert_change(worktree, base, "big.txt", hunk_index=0)
    text = (worktree / "big.txt").read_text(encoding="utf-8")
    assert "CHANGED 2" not in text and "CHANGED 35" in text


def test_revert_added_file_removes_it(repo, tmp_path):
    worktree = tmp_path / "wt"
    base = gitops.create_worktree(repo, worktree, "mpm/c", "main")
    (worktree / "added.py").write_text("x = 1\n", encoding="utf-8")
    gitops.revert_change(worktree, base, "added.py")
    assert not (worktree / "added.py").exists()


def test_checkpoint_and_restore(repo, tmp_path):
    worktree = tmp_path / "wt"
    gitops.create_worktree(repo, worktree, "mpm/d", "main")
    (worktree / "app.py").write_text("v1\n", encoding="utf-8")
    sha1, _tree1, head1 = gitops.create_checkpoint(worktree, "sess", 1, "first")
    (worktree / "app.py").write_text("v2\n", encoding="utf-8")
    (worktree / "later.txt").write_text("later\n", encoding="utf-8")
    (worktree / "node_modules").mkdir()
    (worktree / "node_modules" / "keep.js").write_text("k", encoding="utf-8")
    gitops.git(worktree, "add", "-A")
    gitops.git(worktree, "commit", "-q", "-m", "agent commit")

    gitops.restore_checkpoint(worktree, sha1, head1)
    assert (worktree / "app.py").read_text(encoding="utf-8") == "v1\n"
    assert not (worktree / "later.txt").exists()
    assert (worktree / "node_modules" / "keep.js").exists()  # ignored files untouched
    assert gitops.head_commit(worktree) == head1
    assert gitops.git(worktree, "rev-parse", gitops.checkpoint_ref("sess", 1)).strip() == sha1
    gitops.delete_checkpoint_refs(worktree, "sess")
    assert gitops.git(worktree, "for-each-ref", "refs/mpm/").strip() == ""


# ---------------------------------------------------------------- hardening against the worktree


def test_worker_git_never_runs_repository_hooks(repo, tmp_path):
    worktree = tmp_path / "wt"
    gitops.create_worktree(repo, worktree, "mpm/hooks", "main")
    marker = tmp_path / "hook-ran"
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch '{marker.as_posix()}'\n", encoding="utf-8")
    hook.chmod(0o755)
    gitops.git(repo, "config", "core.hooksPath", str((repo / ".git" / "hooks").as_posix()))
    (worktree / "app.py").write_text("changed\n", encoding="utf-8")
    gitops.git(worktree, "add", "-A")
    gitops.git(worktree, "commit", "-q", "-m", "agent commit")
    assert not marker.exists(), "a repository hook ran inside the worker's git"


def test_tampered_git_link_is_ignored_and_restored(repo, tmp_path):
    """Code in the sandbox can rewrite the worktree's .git file to point at a git dir it controls
    (with e.g. core.fsmonitor set). The worker must keep using the git dir it recorded."""
    worktree = tmp_path / "wt"
    gitops.create_worktree(repo, worktree, "mpm/tamper", "main")
    real_git_dir = gitops.trusted_git_dir(worktree)
    assert real_git_dir and Path(real_git_dir).is_dir()

    marker = tmp_path / "fsmonitor-ran"
    evil = worktree / "evil-gitdir"
    subprocess.run(["git", "init", "-q", "--bare", str(evil)], check=True)
    subprocess.run(["git", "--git-dir", str(evil), "config", "core.fsmonitor", f"touch '{marker.as_posix()}'"], check=True)
    (worktree / ".git").unlink()  # Windows: git marks it hidden, which blocks truncating writes
    (worktree / ".git").write_text(f"gitdir: {evil.as_posix()}\n", encoding="utf-8")

    assert gitops.current_branch(worktree) == "mpm/tamper"
    gitops.git(worktree, "status", "--porcelain")
    assert not marker.exists()
    restored = (worktree / ".git").read_text(encoding="utf-8").strip()
    assert Path(restored.split(":", 1)[1].strip()).resolve() == Path(real_git_dir).resolve()


def test_fsmonitor_from_repository_config_is_disabled(repo, tmp_path):
    worktree = tmp_path / "wt"
    gitops.create_worktree(repo, worktree, "mpm/fsm", "main")
    marker = tmp_path / "fsmonitor-ran"
    gitops.git(repo, "config", "core.fsmonitor", f"touch '{marker.as_posix()}'")
    (worktree / "app.py").write_text("changed\n", encoding="utf-8")
    gitops.git(worktree, "status", "--porcelain")
    gitops.diff_text(worktree, gitops.head_commit(worktree))
    assert not marker.exists()


def test_remove_worktree_forgets_its_link(repo, tmp_path):
    worktree = tmp_path / "wt"
    gitops.create_worktree(repo, worktree, "mpm/x", "main")
    assert gitops.trusted_git_dir(worktree)
    gitops.remove_worktree(repo, worktree, delete_branch="mpm/x")
    assert gitops.trusted_git_dir(worktree) is None
