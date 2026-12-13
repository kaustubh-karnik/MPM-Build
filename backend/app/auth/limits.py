"""Limits on failed sign-ins.

- Per address and account: stops someone guessing one account's password.
- Per account, over all addresses: stops the same attack spread over many addresses. Addresses that signed
  in to the account before don't count and aren't blocked by it, so an attacker can't lock the owner out.

Counts live in Redis when it is configured, so they survive an API restart. If Redis is down, they are kept
in memory: sign-in still works and is still limited.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time

import redis

from app.core.settings import get_mpm_settings

log = logging.getLogger(__name__)

WINDOW_SECONDS = 15 * 60
MAX_PER_ADDRESS = 10
MAX_PER_ACCOUNT = 50
KNOWN_ADDRESS_SECONDS = 30 * 24 * 3600


class MemoryStore:
    def __init__(self) -> None:
        self._values: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def count(self, key: str, ttl: int) -> int:
        """Add one; the count starts over `ttl` seconds after its first attempt."""
        now = time.monotonic()
        with self._lock:
            if len(self._values) > 10_000:
                self._values = {k: v for k, v in self._values.items() if v[1] > now}
            value, expires = self._values.get(key, (0, 0.0))
            if expires <= now:
                value, expires = 0, now + ttl
            self._values[key] = (value + 1, expires)
            return value + 1

    def remember(self, key: str, ttl: int) -> None:
        with self._lock:
            self._values[key] = (1, time.monotonic() + ttl)

    def has(self, key: str) -> bool:
        with self._lock:
            return self._values.get(key, (0, 0.0))[1] > time.monotonic()

    def forget(self, key: str) -> None:
        with self._lock:
            self._values.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._values.clear()


class RedisStore:
    def __init__(self, url: str) -> None:
        self._redis = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)

    def count(self, key: str, ttl: int) -> int:
        with self._redis.pipeline(transaction=True) as pipe:
            pipe.set(key, 0, ex=ttl, nx=True)
            pipe.incr(key)
            return int(pipe.execute()[1])

    def remember(self, key: str, ttl: int) -> None:
        self._redis.set(key, 1, ex=ttl)

    def has(self, key: str) -> bool:
        return bool(self._redis.exists(key))

    def forget(self, key: str) -> None:
        self._redis.delete(key)


def _key(kind: str, *parts: str) -> str:
    return f"mpm:login:{kind}:{hashlib.sha256('|'.join(parts).encode()).hexdigest()[:32]}"


class LoginLimiter:
    def __init__(self) -> None:
        self.memory = MemoryStore()
        self._shared: tuple[str, RedisStore] | None = None

    def _run(self, action):
        url = get_mpm_settings().redis_url
        if url:
            try:
                if self._shared is None or self._shared[0] != url:
                    self._shared = (url, RedisStore(url))
                return action(self._shared[1])
            except redis.RedisError as exc:
                log.warning("sign-in limits: Redis unavailable, counting in memory (%s)", type(exc).__name__)
        return action(self.memory)

    def attempt(self, address: str, email: str) -> bool:
        """Count an attempt before the password is checked, so parallel guesses can't slip past. False: blocked."""

        def action(store) -> bool:
            if store.count(_key("address", address, email), WINDOW_SECONDS) > MAX_PER_ADDRESS:
                return False
            if store.has(_key("known", address, email)):
                return True
            return store.count(_key("account", email), WINDOW_SECONDS) <= MAX_PER_ACCOUNT

        return self._run(action)

    def succeeded(self, address: str, email: str) -> None:
        def action(store) -> None:
            store.forget(_key("address", address, email))
            store.remember(_key("known", address, email), KNOWN_ADDRESS_SECONDS)

        self._run(action)


login_limiter = LoginLimiter()
