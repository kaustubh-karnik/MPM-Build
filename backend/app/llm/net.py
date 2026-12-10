"""Validation of provider base URLs.

Local addresses are allowed on purpose (Ollama, LM Studio and vLLM run on the user's
machine or LAN). Cloud metadata endpoints are always refused: a base URL pointing at
them would let anyone who can edit providers read the host's cloud credentials.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

from app.llm.errors import LlmError

_METADATA_HOSTS = {"metadata.google.internal", "metadata", "metadata.azure.com"}
_METADATA_IPS = {
    ipaddress.ip_address("169.254.169.254"),  # AWS, GCP, Azure, OCI, DigitalOcean
    ipaddress.ip_address("169.254.170.2"),  # AWS ECS task credentials
    ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud
    ipaddress.ip_address("fd00:ec2::254"),  # AWS IPv6
}


def normalize_base_url(raw: str) -> str:
    url = (raw or "").strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LlmError("blocked_url", "Base URL must start with http:// or https:// and include a host.")
    if parsed.username or parsed.password:
        raise LlmError("blocked_url", "Put credentials in the API key field, not in the URL.")
    return url


def _is_metadata_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return address in _METADATA_IPS or (address.version == 4 and address in ipaddress.ip_network("169.254.0.0/16"))


def check_base_url_allowed(url: str, *, resolve: bool = True) -> None:
    """Raise LlmError('blocked_url') if the URL targets a cloud metadata service."""
    host = (urlparse(url).hostname or "").lower()
    if host in _METADATA_HOSTS or _is_metadata_ip(host):
        raise LlmError("blocked_url", "Cloud metadata addresses are not allowed as provider URLs.")
    if not resolve:
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return  # unresolvable now; the request itself will fail with a connection error
    for info in infos:
        if _is_metadata_ip(str(info[4][0])):
            raise LlmError("blocked_url", f"{host} resolves to a cloud metadata address.")
