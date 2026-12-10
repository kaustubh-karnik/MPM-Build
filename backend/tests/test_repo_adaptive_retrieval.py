"""Retrieval stack against the py_shop / node_cart fixture repos.

These used to profile MPM-Build itself and assert test files that never existed.
"""

from app.retrieval.repo_profiler import profile_repository

REPO_STATE = {"commit_sha": None, "dirty": True}


def test_repo_profiler_detects_python_repo(fixture_repo):
    repo_root = fixture_repo("py_shop")
    profile = profile_repository(repo_root, repo_state=REPO_STATE)

    assert profile["primary_language"] == "python"
    assert profile["services"]
    assert "pytest" in profile["frameworks"]


def test_repo_profiler_detects_javascript_repo(fixture_repo):
    repo_root = fixture_repo("node_cart")
    profile = profile_repository(repo_root, repo_state=REPO_STATE)

    assert profile["primary_language"] == "javascript"
    assert profile["services"]
