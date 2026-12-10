"""Encryption for secrets stored in the database (LLM keys, GitHub tokens, ...).

Secrets are encrypted with Fernet (AES-128-CBC + HMAC-SHA256) under the master key.
The master key comes from MPM_MASTER_KEY or, if unset, is generated once and kept
in `<data_dir>/master.key`. Losing that key makes stored secrets unreadable, so
the data volume must be backed up together with the database.
"""

from __future__ import annotations

import os
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.core.settings import get_mpm_settings


class SecretDecryptionError(RuntimeError):
    pass


def _load_or_create_master_key() -> bytes:
    settings = get_mpm_settings()
    if settings.master_key:
        return settings.master_key.strip().encode("ascii")

    key_path = settings.data_dir / "master.key"
    if key_path.exists():
        return key_path.read_bytes().strip()

    key = Fernet.generate_key()
    # Create with owner-only permissions where the OS supports it.
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key)
    return key


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    try:
        return Fernet(_load_or_create_master_key())
    except ValueError as exc:
        raise RuntimeError(
            "MPM_MASTER_KEY is not a valid Fernet key. Generate one with: "
            'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
        ) from exc


def reset_secrets_cache() -> None:
    _fernet.cache_clear()


def encrypt_secret(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretDecryptionError(
            "Stored secret could not be decrypted; the master key may have changed."
        ) from exc


def mask_secret(plaintext: str, visible: int = 4) -> str:
    """Display form for the UI, e.g. 'sk-…a91f'. Never return the full value to clients."""
    value = plaintext or ""
    if len(value) <= visible * 2:
        return "•" * len(value)
    prefix = value[:3] if value[:3].isascii() else ""
    return f"{prefix}…{value[-visible:]}"
