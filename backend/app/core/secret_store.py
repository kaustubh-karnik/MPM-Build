"""Named, encrypted secrets in the database."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.secrets import decrypt_secret, encrypt_secret, mask_secret
from app.db.models import StoredSecret


def set_secret(db: Session, name: str, value: str) -> StoredSecret:
    record = db.scalar(select(StoredSecret).where(StoredSecret.name == name))
    if record is None:
        record = StoredSecret(name=name, ciphertext="", hint="")
        db.add(record)
    record.ciphertext = encrypt_secret(value)
    record.hint = mask_secret(value)
    return record


def get_secret(db: Session, name: str) -> str | None:
    record = db.scalar(select(StoredSecret).where(StoredSecret.name == name))
    return decrypt_secret(record.ciphertext) if record else None


def get_secret_hint(db: Session, name: str) -> str | None:
    record = db.scalar(select(StoredSecret).where(StoredSecret.name == name))
    return record.hint if record else None


def delete_secret(db: Session, name: str) -> None:
    record = db.scalar(select(StoredSecret).where(StoredSecret.name == name))
    if record is not None:
        db.delete(record)
