"""Risky changes: lines in a diff that a person should look at before merging.

Plain pattern checks on the lines a change adds (and, for access checks, removes). They are warnings and never change
the verdict: every one of these has legitimate uses, and a pattern can't tell. Secrets are named, never quoted.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from typing import Any

from app.agent.verify import is_test_path

MAX_RISKS = 20
MAX_LINE_CHARS = 2_000  # minified code: nothing useful to point at, and slow to search

_CI = re.compile(r"(^|/)(\.github/(workflows|actions)/|\.circleci/|\.gitlab-ci\.ya?ml$|azure-pipelines\.ya?ml$|bitbucket-pipelines\.yml$|Jenkinsfile$)")
_DOCS = re.compile(r"\.(md|mdx|rst|txt|adoc)$", re.IGNORECASE)
LOCK_FILE = re.compile(r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|Cargo\.lock|go\.sum|composer\.lock|Gemfile\.lock)$")
_ENV_FILE = re.compile(r"(^|/)\.env(\.(?!example|sample|template|dist)[\w.-]+)?$")
_COMMENT = re.compile(r"^\s*(#(?!!)|//|\*|/\*|<!--|--\s)")

_TLS = re.compile(
    r"\bverify\s*=\s*False\b|rejectUnauthorized['\"]?\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED|InsecureSkipVerify\s*:\s*true"
    r"|_create_unverified_context|\bCERT_NONE\b|check_hostname\s*=\s*False|strict-ssl[=\s]+false|sslVerify[=\s]+false"
    r"|\bcurl\b[^|;&]*\s(-\w*k\w*|--insecure)\s|danger_accept_invalid_certs\(true\)"
)
_EXEC = re.compile(
    r"(?<![\w.])(eval|exec)\s*\(|\bnew Function\s*\(|\bshell\s*=\s*True\b|\bos\.(system|popen)\s*\(|\bchild_process\b|\bexecSync\s*\("
    r"|\bpickle\.loads?\s*\(|\byaml\.load\s*\((?!.*Safe)|\bRuntime\.getRuntime\(\)\.exec"
)
_HTML = re.compile(r"dangerouslySetInnerHTML|\.innerHTML\s*=|\|\s*safe\b|\bmark_safe\s*\(|\bv-html\b")
_AUTH_OFF = re.compile(
    r"\bcsrf_exempt\b|\bAllowAny\b|permission_classes\s*=\s*[\[(]\s*[\])]|verify_signature['\"]?\s*:\s*False|\bpermitAll\s*\("
    r"|algorithms?['\"]?\s*[:=]\s*\[?\s*['\"]none['\"]|@AllowAnonymous\b"
)
_AUTH_CHECK = re.compile(
    r"@(login_required|permission_required|jwt_required|requires_auth|PreAuthorize|Secured|Authorize|UseGuards)\b|\bIsAuthenticated\b"
    r"|\b(require|ensure|check|verify|is)_?(auth\w*|admin|login|user|permissions?|token|role)\b|\bauthenticate(Token|User|JWT)?\b|\bauthMiddleware\b",
    re.IGNORECASE,
)
_SKIP_TEST = re.compile(r"@(pytest\.mark\.(skip|xfail)|unittest\.skip|Disabled|Ignore)\b|\bpytest\.skip\(|\b(it|test|describe)\.(skip|only|todo)\(|\b(xit|xdescribe|fdescribe|fit)\(|\bt\.Skip\(")
_INSTALL_SCRIPT = re.compile(r'"(pre|post)?install"\s*:')
_TOKEN = re.compile(
    r"\b(gh[pousr]_\w{30,}|github_pat_\w{30,}|sk-[\w-]{20,}|gsk_\w{30,}|xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|AIza[\w-]{35}|glpat-[\w-]{20,}"
    r"|eyJ[\w-]{10,}\.eyJ[\w-]{10,}\.[\w-]{10,})|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
_SECRET = re.compile(
    r"(password|passwd|secret|api_?key|access_?key|private_?key|auth_?token|access_?token)\w*['\"]?\s*[:=]\s*(['\"])(?P<value>[^'\"\s]{8,})\2", re.IGNORECASE
)
_PLACEHOLDER = re.compile(r"\$\{|\{\{|<|^\*+$|example|change_?me|placeholder|your[_-]|dummy|xxxx|process\.env|^[a-z]+([_./-][a-z]+)+$", re.IGNORECASE)


def _numbered(file: Any) -> Iterator[tuple[str, int, str]]:
    """(sign, line number in the new file, text) for added and removed lines."""
    for hunk in file.hunks:
        match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)", hunk.header)
        number = int(match.group(1)) if match else 1
        for line in hunk.lines:
            if line.startswith("+"):
                yield "+", number, line[1:]
                number += 1
            elif line.startswith("-"):
                yield "-", max(number, 1), line[1:]
            elif not line.startswith("\\"):
                number += 1


def _has_secret(text: str) -> bool:
    if _TOKEN.search(text):
        return True
    match = _SECRET.search(text)
    return bool(match) and not _PLACEHOLDER.search(match.group("value"))


def risky_changes(files: list[Any]) -> list[dict[str, Any]]:
    """[{kind, path, line, message}] for a parsed diff (gitops.FileDiff)."""
    found: dict[tuple[str, str], dict[str, Any]] = {}

    def add(kind: str, path: str, line: int | None, message: str) -> None:
        found.setdefault((kind, path), {"kind": kind, "path": path, "line": line, "message": message})

    # A line that is only moved or indented differently isn't new, also across files.
    changes = [(f, [(s, n, t) for s, n, t in _numbered(f) if len(t) <= MAX_LINE_CHARS]) for f in files]
    removed = Counter(t.strip() for _f, lines in changes for s, _n, t in lines if s == "-")
    added = Counter(t.strip() for _f, lines in changes for s, _n, t in lines if s == "+")
    for file, lines in changes:
        path, test = file.path, is_test_path(file.path)
        if _CI.search(path) or (file.old_path and _CI.search(file.old_path)):
            add("ci", path, None, "Changes the CI workflow, which runs with the repository's permissions")
        if file.status == "deleted":
            gone = next((n for s, n, t in lines if s == "-" and not test and _AUTH_CHECK.search(t) and not _COMMENT.match(t) and not added[t.strip()]), None)
            if gone and not _DOCS.search(path):
                add("auth", path, None, "Deletes a file that checks access")
            continue
        if _ENV_FILE.search(path):
            add("secret", path, None, "Adds or changes an environment file, which usually holds secrets")
        if LOCK_FILE.search(path):
            continue
        auth_added = 0
        auth_removed: list[int] = []
        for sign, number, text in lines:
            moved = bool(removed[text.strip()]) if sign == "+" else bool(added[text.strip()])
            if moved:
                continue
            if sign == "+" and not test and _has_secret(text):  # in a comment or a document it leaks just as well
                add("secret", path, number, "Looks like a password or key written into the code")
            if _DOCS.search(path) or _COMMENT.match(text):
                continue
            if _AUTH_CHECK.search(text) and not test:
                if sign == "+":
                    auth_added += 1
                else:
                    auth_removed.append(number)
            if sign == "-":
                continue
            if test:
                if _SKIP_TEST.search(text):
                    add("skipped_test", path, number, "Skips tests, or runs only some of them")
                continue
            if _TLS.search(text + " "):
                add("tls", path, number, "Turns off certificate checks")
            if _EXEC.search(text):
                add("exec", path, number, "Runs a shell command or evaluates code or data as code")
            if _HTML.search(text):
                add("html", path, number, "Inserts HTML without escaping it")
            if _AUTH_OFF.search(text):
                add("auth", path, number, "Opens something without an access check")
            if path.endswith("package.json") and _INSTALL_SCRIPT.search(text):
                add("install_script", path, number, "Adds a script that runs on every install")
        if len(auth_removed) > auth_added:
            add("auth", path, auth_removed[0], "Removes an access check")
    return list(found.values())[:MAX_RISKS]


def describe(risk: dict[str, Any]) -> str:
    where = f"{risk['path']}:{risk['line']}" if risk.get("line") else risk["path"]
    return f"{risk['message']} ({where})"
