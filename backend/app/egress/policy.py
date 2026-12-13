"""Which hosts a restricted sandbox may connect to. Pure functions."""

from __future__ import annotations

import ipaddress
import re

# Package registries. Not code hosts such as github.com: anyone can push to a repository there, so a sandbox that
# reaches them can send the code anywhere. An admin can add them per project.
PACKAGE_HOSTS = (
    "pypi.org", "files.pythonhosted.org",
    "registry.npmjs.org", "registry.yarnpkg.com", "repo.yarnpkg.com", "nodejs.org",
    "proxy.golang.org", "sum.golang.org",
    "crates.io", "index.crates.io", "static.crates.io", "static.rust-lang.org",
    "rubygems.org", "index.rubygems.org",
    "repo.maven.apache.org", "repo1.maven.org", "plugins.gradle.org", "plugins-artifacts.gradle.org", "services.gradle.org",
    "packagist.org", "repo.packagist.org",
    "api.nuget.org",
)  # fmt: skip
MAX_EXTRA_HOSTS = 50
_LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
_HOST = re.compile(rf"(?:{_LABEL}\.)+[a-z][a-z0-9-]{{0,61}}[a-z0-9]")  # the last part has a letter first: not an IP address
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def clean_host(value: str) -> str:
    """An allowlist entry: example.com, *.example.com (its subdomains), or either with :port. ValueError if it isn't one."""
    entry = str(value).strip().lower().removeprefix("https://").rstrip("/")
    name, colon, port = entry.partition(":")
    if len(name) > 253 or not _HOST.fullmatch(name.removeprefix("*.")) or (colon and not valid_port(port)):
        raise ValueError(f"{str(value)[:100]!r} is not a host name (examples: github.com, *.example.com, npm.example.com:8443).")
    return name if port in ("", "443") else f"{name}:{int(port)}"


def valid_port(text: str) -> bool:
    return bool(re.fullmatch(r"[0-9]{1,5}", text)) and 0 < int(text) < 65536


def parse_target(target: str) -> tuple[str, int] | None:
    """host:port from a CONNECT request. None for IP addresses and anything else that isn't a plain host name."""
    name, _, port = target.lower().rpartition(":")
    name = name.removesuffix(".")
    return (name, int(port)) if len(name) <= 253 and _HOST.fullmatch(name) and valid_port(port) else None


def allowed(host: str, port: int, extra: list[str]) -> bool:
    if port == 443 and host in PACKAGE_HOSTS:
        return True
    for entry in extra:
        name, _, wanted = entry.partition(":")
        if port == int(wanted or 443) and (host.endswith(name[1:]) if name.startswith("*.") else host == name):
            return True
    return False


def public_address(text: str) -> bool:
    """False for this machine, the local network, cloud metadata and the like, also in disguise."""
    address = ipaddress.ip_address(text.partition("%")[0])
    if isinstance(address, ipaddress.IPv6Address):
        inner = address.ipv4_mapped or address.sixtofour or (address.teredo or (None, None))[1]
        if address in _NAT64:
            inner = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if inner is not None:
            return public_address(str(inner))
    return address.is_global and not address.is_multicast and not address.is_reserved


def server_name(record: bytes) -> str | None:
    """The host a TLS connection is for (SNI), from its first record. None if it doesn't say, or isn't TLS.

    Many registries share their addresses with millions of other sites on the same CDN, and the CDN picks the site
    by this name. Without comparing it, "CONNECT registry.npmjs.org" could be used to talk to any of them.
    """
    try:
        if record[0] != 22 or record[5] != 1:  # handshake record, ClientHello
            return None
        hello = record[9 : 9 + int.from_bytes(record[6:9], "big")]
        if len(hello) != int.from_bytes(record[6:9], "big"):
            return None
        at = 34  # version, random
        at += 1 + hello[at]  # session id
        at += 2 + int.from_bytes(hello[at : at + 2], "big")  # cipher suites
        at += 1 + hello[at]  # compression methods
        end = at + 2 + int.from_bytes(hello[at : at + 2], "big")
        at += 2
        names = []
        while at + 4 <= min(end, len(hello)):
            kind, size = int.from_bytes(hello[at : at + 2], "big"), int.from_bytes(hello[at + 2 : at + 4], "big")
            if kind == 0:
                data = hello[at + 4 : at + 4 + size]
                length = int.from_bytes(data[3:5], "big")
                if data[2] != 0 or len(data) != 5 + length:  # exactly one name, of type host_name
                    return None
                names.append(data[5:].decode("ascii").lower())
            at += 4 + size
        return names[0] if len(names) == 1 else None
    except (IndexError, UnicodeDecodeError):
        return None
