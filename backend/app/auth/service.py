from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.security import (
    MIN_PASSWORD_LENGTH,
    hash_password,
    hash_token,
    new_api_token,
    new_session_token,
    verify_password,
)
from app.core.settings import get_mpm_settings
from app.db.models import ApiToken, AuthSession, User, utcnow

# A hash to verify against when the email is unknown, so response time
# doesn't reveal which emails exist.
_DUMMY_HASH = hash_password("mpm-dummy-password-for-timing")
_setup_lock = threading.Lock()


class AuthError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def validate_new_credentials(email: str, password: str) -> None:
    if "@" not in email or len(email) > 320:
        raise AuthError("Enter a valid email address.")
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise AuthError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")


def user_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(User)) or 0)


def setup_required(db: Session) -> bool:
    return user_count(db) == 0


def create_initial_admin(db: Session, email: str, password: str, display_name: str | None) -> User:
    email = normalize_email(email)
    validate_new_credentials(email, password)
    # The lock closes the race where two first-run requests both see zero users.
    with _setup_lock:
        if not setup_required(db):
            raise AuthError("Setup has already been completed.", status_code=409)
        user = User(
            email=email,
            display_name=(display_name or "").strip() or None,
            password_hash=hash_password(password),
            is_admin=True,
        )
        db.add(user)
        db.commit()
    return user


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None:
        verify_password(_DUMMY_HASH, password)
        return None
    if not verify_password(user.password_hash, password):
        return None
    return user


def start_session(db: Session, user: User, user_agent: str | None) -> str:
    token = new_session_token()
    ttl = timedelta(hours=get_mpm_settings().session_ttl_hours)
    db.add(
        AuthSession(
            user_id=user.id,
            token_hash=hash_token(token),
            expires_at=utcnow() + ttl,
            user_agent=(user_agent or "")[:500] or None,
        )
    )
    user.last_login_at = utcnow()
    db.commit()
    return token


def end_session(db: Session, token: str | None) -> None:
    if not token:
        return
    session = db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
    if session is not None:
        db.delete(session)
        db.commit()


def user_for_session_token(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    session = db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
    if session is None:
        return None
    if session.expires_at <= utcnow():
        db.delete(session)
        db.commit()
        return None
    return session.user


def user_for_api_token(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    record = db.scalar(select(ApiToken).where(ApiToken.token_hash == hash_token(token)))
    if record is None:
        return None
    if record.expires_at is not None and record.expires_at <= utcnow():
        return None
    record.last_used_at = utcnow()
    db.commit()
    return record.user


def create_api_token(db: Session, user: User, name: str) -> tuple[ApiToken, str]:
    name = (name or "").strip()
    if not name:
        raise AuthError("Token name is required.")
    token = new_api_token()
    record = ApiToken(user_id=user.id, name=name[:200], token_hash=hash_token(token), token_hint=token[-4:])
    db.add(record)
    db.commit()
    return record, token


class LoginRateLimiter:
    """In-memory limiter on failed logins per (client, email). Fine for a single API process."""

    def __init__(self, max_failures: int = 10, window_seconds: int = 15 * 60):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures[key]
        while bucket and now - bucket[0] > self.window_seconds:
            bucket.popleft()
        return bucket

    def is_blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.max_failures

    def record_failure(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._prune(key, now).append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


login_rate_limiter = LoginRateLimiter()
