"""The files a release is made from agree with each other."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

from app import __version__

ROOT = Path(__file__).resolve().parents[2]
if not (ROOT / "compose.release.yml").exists():
    pytest.skip("needs the whole repository, not only backend/", allow_module_level=True)

spec = importlib.util.spec_from_file_location("release_notes", ROOT / "scripts" / "release_notes.py")
release_notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_notes)


def test_every_file_names_the_version_being_worked_on():
    stated = release_notes.versions()
    stated["backend/app/__init__.py"] = {v.removesuffix("-dev") for v in stated["backend/app/__init__.py"]}
    assert stated == dict.fromkeys(stated, {__version__.removesuffix("-dev")})


def test_notes_are_the_text_of_one_version():
    changelog = "# Changelog\n\n## [Unreleased]\n\nlater\n\n## [0.2.0] - 2026-12-20\n\n### Added\n\n- a\n\n## [0.2.0-rc.1]\n\n- b\n\n[0.2.0]: https://x\n"
    assert release_notes.notes(changelog, "0.2.0") == "### Added\n\n- a"
    assert release_notes.notes(changelog, "0.2.0-rc.1") == "- b"
    assert release_notes.notes(changelog, "0.1.0") == ""


def test_a_wrong_version_is_refused():
    found = "\n".join(release_notes.problems("9.9.9"))
    for path in ("backend/app/__init__.py", "frontend/nextjs/package.json", "compose.release.yml", "CHANGELOG.md"):
        assert path in found


def test_every_action_is_pinned_to_a_commit():
    """A tag can be moved to other code; a commit can't."""
    files = [*(ROOT / ".github").rglob("*.yml")]
    uses = [(f.name, line.strip()) for f in files for line in f.read_text(encoding="utf-8").splitlines() if re.match(r"\s*(- )?uses:", line)]
    assert len(uses) > 10
    assert [u for u in uses if not re.search(r"uses: (\./\S+|\S+@[0-9a-f]{40} # v[\d.]+)$", u[1])] == []
