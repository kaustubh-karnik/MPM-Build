"""Create or complete .env for docker compose (stdlib only).

- No .env: copy .env.example and fill in generated secrets.
- Existing .env: keep every line; only add or fill MPM_POSTGRES_PASSWORD,
  MPM_MASTER_KEY and MPM_SETUP_TOKEN when they are missing or empty. Never overwrites a set value.
- A relative MPM_HOST_PROJECTS_DIR (like ./projects) is rewritten as the same folder's
  absolute path: sandbox containers are created through the Docker API, which needs it.
"""

from __future__ import annotations

import base64
import os
import re
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"
EXAMPLE_PATH = ROOT / ".env.example"


def generated_values() -> dict[str, str]:
    return {
        "MPM_POSTGRES_PASSWORD": secrets.token_urlsafe(24),
        # Same format as cryptography's Fernet.generate_key().
        "MPM_MASTER_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"),
        "MPM_SETUP_TOKEN": secrets.token_urlsafe(18),
    }


def fill(text: str, values: dict[str, str]) -> tuple[str, list[str]]:
    changed: list[str] = []
    for key, value in values.items():
        pattern = re.compile(rf"^{key}=(.*)$", re.MULTILINE)
        match = pattern.search(text)
        if match is None:
            text = text.rstrip("\n") + f"\n{key}={value}\n"
            changed.append(f"added {key}")
        elif not match.group(1).strip():
            text = text[: match.start()] + f"{key}={value}" + text[match.end() :]
            changed.append(f"filled {key}")
    return text, changed


def absolutize_projects_dir(text: str) -> tuple[str, list[str]]:
    match = re.compile(r"^MPM_HOST_PROJECTS_DIR=(.*)$", re.MULTILINE).search(text)
    if match is None:
        return text, []
    value = match.group(1).strip().strip('"').strip("'")
    if not value or value.startswith("/") or re.match(r"^[A-Za-z]:[\/]", value):
        return text, []
    path = Path(os.path.expanduser(value))
    if not path.is_absolute():
        path = (ROOT / path).resolve()
    path.mkdir(parents=True, exist_ok=True)
    text = text[: match.start()] + f"MPM_HOST_PROJECTS_DIR={path.as_posix()}" + text[match.end() :]
    return text, [f"made MPM_HOST_PROJECTS_DIR absolute ({path.as_posix()})"]


def main() -> None:
    if ENV_PATH.exists():
        source = ENV_PATH.read_text(encoding="utf-8")
        origin = ".env (existing)"
    else:
        source = EXAMPLE_PATH.read_text(encoding="utf-8")
        origin = ".env.example"

    text, changed = fill(source, generated_values())
    text, more = absolutize_projects_dir(text)
    changed += more
    if not changed and ENV_PATH.exists():
        print(".env is complete; nothing changed.")
        return

    ENV_PATH.write_text(text, encoding="utf-8")
    print(f"Wrote .env from {origin}: {', '.join(changed) or 'no changes'}.")
    print("Keep .env private and back up MPM_MASTER_KEY: stored secrets can't be decrypted without it.")

    if any(item.endswith("MPM_SETUP_TOKEN") for item in changed):
        token = re.search(r"^MPM_SETUP_TOKEN=(.*)$", text, re.MULTILINE).group(1)
        print(f"\nSetup code for creating the first admin account: {token}")
        print("The first-run page asks for it. An install that already has an account doesn't need it.")


if __name__ == "__main__":
    main()
