"""Checks that a version is ready to release and prints its notes from CHANGELOG.md.

    python scripts/release_notes.py v0.2.0

The release workflow runs it first, so a forgotten version number stops a release before anything is built.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def versions() -> dict[str, set[str]]:
    """Every place that states MPM's version."""
    return {
        "backend/app/__init__.py": set(re.findall(r'^__version__ = "(.+)"$', read("backend/app/__init__.py"), re.M)),
        "frontend/nextjs/package.json": {json.loads(read("frontend/nextjs/package.json"))["version"]},
        "compose.release.yml": set(re.findall(r"\$\{MPM_VERSION:-([^}]+)\}", read("compose.release.yml"))),
    }


def notes(changelog: str, version: str) -> str:
    """The text under `## [version]`, up to the next version."""
    match = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## |^\[[^\]]+\]: |\Z)", changelog, re.M | re.S)
    return match.group(1).strip() if match else ""


def problems(version: str) -> list[str]:
    found = [
        f"{path} says {', '.join(sorted(stated)) or 'nothing'}, not {version}"
        for path, stated in versions().items()
        if stated != {version}
    ]
    if not notes(read("CHANGELOG.md"), version):
        found.append(f"CHANGELOG.md has no text under '## [{version}]'")
    return found


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) == 2 else ""
    if not re.fullmatch(r"v\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?", tag):
        print("Usage: python scripts/release_notes.py v1.2.3", file=sys.stderr)
        return 2
    found = problems(tag[1:])
    if found:
        print(f"{tag} can't be released:", *found, sep="\n- ", file=sys.stderr)
        return 1
    sys.stdout.reconfigure(encoding="utf-8")
    print(notes(read("CHANGELOG.md"), tag[1:]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
