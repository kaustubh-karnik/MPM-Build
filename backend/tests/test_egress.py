"""The restricted network: which sites a sandbox can reach, and the ways around it that must not work."""

from __future__ import annotations

import asyncio
import json
import ssl

import pytest

from app.egress import policy, proxy, relay


def client_hello(name: str | None) -> bytes:
    """What a real TLS client sends first."""
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    out = ssl.MemoryBIO()
    with pytest.raises(ssl.SSLWantReadError):
        context.wrap_bio(ssl.MemoryBIO(), out, server_hostname=name).do_handshake()
    return out.read()


# ---------------------------------------------------------------- rules


@pytest.mark.parametrize(
    ("target", "ok"),
    [
        ("pypi.org:443", True), ("PyPI.org:443", True), ("pypi.org.:443", True), ("registry.npmjs.org:443", True),
        ("pypi.org:80", False), ("pypi.org:22", False), ("evil.com:443", False), ("evilpypi.org:443", False), ("x.pypi.org:443", False),
        ("pypi.org.evil.com:443", False), ("github.com:443", False),
        ("ok.example:443", True), ("a.sub.example:443", True), ("sub.example:443", False), ("asub.example:443", False),
        ("ok.example:8443", False), ("port.example:8443", True), ("port.example:443", False),
    ],
)  # fmt: skip
def test_allowed_sites(target, ok):
    assert policy.allowed(*policy.parse_target(target), ["ok.example", "*.sub.example", "port.example:8443"]) is ok


@pytest.mark.parametrize(
    "target",
    ["10.0.0.1:443", "127.0.0.1:443", "2130706433:443", "0x7f.1:443", "[::1]:443", "localhost:443", "postgres:5432", "pypi.org",
     "pypi.org:", "pypi.org:0", "pypi.org:-1", "pypi.org:443:443", "user@pypi.org:443", "pypi.org\0.evil.com:443", "pypi.org:４４３", ":443", ""],
)  # fmt: skip
def test_targets_that_are_not_plain_host_names(target):
    assert policy.parse_target(target) is None


@pytest.mark.parametrize(
    ("address", "ok"),
    [
        ("151.101.0.223", True), ("2a04:4e42::223", True),
        ("127.0.0.1", False), ("10.1.2.3", False), ("172.17.0.1", False), ("192.168.1.1", False), ("169.254.169.254", False),
        ("100.100.100.200", False), ("0.0.0.0", False), ("224.0.0.1", False), ("255.255.255.255", False),
        ("::1", False), ("::", False), ("fe80::1%eth0", False), ("fd00:ec2::254", False), ("ff0e::1", False),
        ("::ffff:169.254.169.254", False), ("64:ff9b::a9fe:a9fe", False), ("2002:a9fe:a9fe::1", False),
    ],
)  # fmt: skip
def test_private_addresses(address, ok):
    assert policy.public_address(address) is ok


def test_server_name_from_a_real_handshake():
    assert policy.server_name(client_hello("pypi.org")) == "pypi.org"
    assert policy.server_name(client_hello(None)) is None
    whole = client_hello("pypi.org")
    for cut in range(len(whole)):
        assert policy.server_name(whole[:cut]) is None  # never an exception, never a guess
    assert policy.server_name(b"GET / HTTP/1.1\r\nHost: pypi.org\r\n\r\n") is None


# ---------------------------------------------------------------- relay and proxy together


class Site:
    """Stands in for a site on the internet: answers with what it received."""

    def __init__(self):
        self.received = b""

    async def __call__(self, reader, writer):
        while data := await reader.read(65536):
            self.received += data
            writer.write(b"echo:" + data)
            await writer.drain()
        writer.close()


def _talk(monkeypatch, request: bytes, then: bytes = b"", *, allow=(), addresses=("151.101.0.223",)) -> tuple[bytes, bytes, list]:
    """sandbox → relay → proxy → site. Returns what the sandbox got, what the site got, and where the proxy connected."""
    site, connected = Site(), []

    async def go() -> bytes:
        async def getaddrinfo(host, port, **_kwargs):
            return [(0, 0, 0, "", (a, port)) for a in addresses]

        site_server = await asyncio.start_server(site, "127.0.0.1", 0)
        real_open = asyncio.open_connection

        async def open_connection(address, port):
            connected.append((address, port))
            return await real_open("127.0.0.1", site_server.sockets[0].getsockname()[1])

        proxy_server = await asyncio.start_server(proxy.handle, "127.0.0.1", 0, limit=proxy.MAX_HEAD)  # Windows has no Unix sockets

        async def open_unix(_path):
            return await real_open("127.0.0.1", proxy_server.sockets[0].getsockname()[1])

        monkeypatch.setattr(asyncio, "open_unix_connection", open_unix, raising=False)
        monkeypatch.setattr(proxy.asyncio.get_running_loop(), "getaddrinfo", getaddrinfo, raising=False)
        hello = json.dumps({"session": "s1", "allow": list(allow)}).encode() + b"\n"
        relay_server = await asyncio.start_server(lambda r, w: relay.handle(r, w, hello), "127.0.0.1", 0)
        reader, writer = await real_open("127.0.0.1", relay_server.sockets[0].getsockname()[1])
        monkeypatch.setattr(proxy.asyncio, "open_connection", open_connection)
        writer.write(request)
        got = await asyncio.wait_for(reader.read(65536), 5)
        if then and b" 200 " in got:
            writer.write(then)
            got += await asyncio.wait_for(reader.read(65536), 5)
        writer.close()
        for server in (relay_server, proxy_server, site_server):
            server.close()
        await asyncio.sleep(0.05)
        return got

    return asyncio.run(go()), site.received, connected


CONNECT = b"CONNECT %s HTTP/1.1\r\nHost: x\r\n\r\n"


def test_a_package_site_works(monkeypatch):
    hello = client_hello("pypi.org")
    got, received, connected = _talk(monkeypatch, CONNECT % b"pypi.org:443", hello)
    assert got == b"HTTP/1.1 200 Connection established\r\n\r\necho:" + hello
    assert received == hello and connected == [("151.101.0.223", 443)]


def test_another_site_is_blocked_and_reported(monkeypatch, capsys):
    got, _, connected = _talk(monkeypatch, CONNECT % b"evil.com:443")
    assert got.startswith(b"HTTP/1.1 403 Blocked by MPM: evil.com is not on")
    assert connected == []
    assert json.loads(capsys.readouterr().out)["blocked"].startswith("evil.com is not on")


@pytest.mark.parametrize("name", ["evil.com", None])
def test_a_package_sites_address_cannot_be_used_for_another_site(monkeypatch, name):
    """The same CDN serves both, and would pass it on to evil.com."""
    _, received, _ = _talk(monkeypatch, CONNECT % b"pypi.org:443", client_hello(name))
    assert received == b""


def test_only_tls_goes_through(monkeypatch):
    _, received, _ = _talk(monkeypatch, CONNECT % b"pypi.org:443", b"GET / HTTP/1.1\r\nHost: evil.com\r\n\r\n")
    assert received == b""


@pytest.mark.parametrize("addresses", [("169.254.169.254",), ("10.0.0.5", "::1")])
def test_an_allowed_name_cannot_point_into_the_local_network(monkeypatch, addresses):
    got, _, connected = _talk(monkeypatch, CONNECT % b"ok.example:443", allow=["ok.example"], addresses=addresses)
    assert b"403 Blocked by MPM: ok.example is a private address" in got and connected == []


def test_public_addresses_are_used_when_a_name_has_both(monkeypatch):
    *_, connected = _talk(monkeypatch, CONNECT % b"pypi.org:443", client_hello("pypi.org"), addresses=("10.0.0.5", "151.101.0.223"))
    assert connected == [("151.101.0.223", 443)]


@pytest.mark.parametrize(
    "request_", [b"GET http://pypi.org/simple/ HTTP/1.1\r\n\r\n", CONNECT % b"1.2.3.4:443", b'{"session":"x","allow":["evil.com"]}\nCONNECT evil.com:443 HTTP/1.1\r\n\r\n']
)
def test_other_requests_are_refused(monkeypatch, request_):
    got, _, connected = _talk(monkeypatch, request_)
    assert b"403 Blocked by MPM" in got and connected == []


def test_an_extra_port_an_admin_allowed_needs_no_tls(monkeypatch):
    _, received, connected = _talk(monkeypatch, CONNECT % b"git.example:2222", b"SSH-2.0-x", allow=["git.example:2222"])
    assert received == b"SSH-2.0-x" and connected == [("151.101.0.223", 2222)]
