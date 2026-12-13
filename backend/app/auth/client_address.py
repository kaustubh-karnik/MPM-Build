"""The address a request really comes from.

X-Forwarded-For is only believed when the connection comes from one of our own proxies
(MPM_TRUSTED_PROXIES). Each proxy appends the address it saw, so the list is read from the right: the
first address that isn't one of our proxies is the client. Anything further left was sent by the client.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time

from fastapi import Request

from app.core.settings import get_mpm_settings

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network

RESOLVE_SECONDS = 30  # a container can get a new address when it is recreated
_cache: dict[str, tuple[float, list[Network]]] = {}
_lock = threading.Lock()


def _parse(value: str) -> Address | None:
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address  # Node reports ::ffff:172.18.0.5


def _networks(entry: str) -> list[Network]:
    """An IP, a CIDR range, or a host name such as a compose service."""
    try:
        return [ipaddress.ip_network(entry, strict=False)]
    except ValueError:
        pass
    now = time.monotonic()
    with _lock:
        cached = _cache.get(entry)
    if cached and cached[0] > now:
        return cached[1]
    try:
        found = {_parse(info[4][0]) for info in socket.getaddrinfo(entry, None)}
    except OSError:  # e.g. the optional caddy container isn't running
        found = set()
    networks = [ipaddress.ip_network(a) for a in found if a is not None]
    with _lock:
        _cache[entry] = (now + RESOLVE_SECONDS, networks)
    return networks


def client_address(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    forwarded = [part for header in request.headers.getlist("x-forwarded-for") for part in header.split(",")]
    address = _parse(peer)
    if address is None or not forwarded:
        return str(address or peer)
    entries = [e.strip() for e in get_mpm_settings().trusted_proxies.split(",") if e.strip()]
    trusted = [network for entry in entries for network in _networks(entry)]
    for part in reversed(forwarded):
        if not any(address in network for network in trusted):
            break
        hop = _parse(part)
        if hop is None:
            break
        address = hop
    return str(address)
