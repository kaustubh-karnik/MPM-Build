"""The proxy service:  python -m app.egress.proxy

Listens on a Unix socket that only relays mount. A connection starts with one JSON line from the relay (its session
and the project's extra hosts), then whatever a program in the sandbox sent: an HTTP CONNECT request. It has no
secrets, and no route to MPM's own services.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import sys

from app.egress import SOCKET, policy

log = logging.getLogger("mpm.egress")

MAX_HEAD = 16 * 1024
HEAD_SECONDS = 20
CONNECT_SECONDS = 15
IDLE_SECONDS = 15 * 60
MAX_CONNECTIONS = 1024
CHUNK = 64 * 1024


class Blocked(Exception):
    """The message is shown to the program in the sandbox, and by MPM in the command's output."""


async def _resolve(host: str, port: int) -> list[str]:
    """Public addresses only, and the same ones are then connected to: the name isn't looked up a second time."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ConnectionError(f"{host} could not be found") from exc
    addresses = list(dict.fromkeys(str(info[4][0]) for info in found))
    public = [a for a in addresses if policy.public_address(a)]
    if not public:
        raise Blocked(f"{host} is a private address")
    return public


async def _connect(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    error: Exception | None = None
    for address in await _resolve(host, port):
        try:
            return await asyncio.wait_for(asyncio.open_connection(address, port), CONNECT_SECONDS)
        except (OSError, TimeoutError) as exc:
            error = exc
    raise ConnectionError(f"{host} didn't answer") from error


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await asyncio.wait_for(reader.read(CHUNK), IDLE_SECONDS):
        writer.write(data)
        await writer.drain()
    if writer.can_write_eof():
        writer.write_eof()


async def _first_record(reader: asyncio.StreamReader) -> bytes:
    head = await reader.readexactly(5)
    if head[0] != 22:  # not TLS: what looks like a length here isn't one
        return head
    return head + await reader.readexactly(int.from_bytes(head[3:5], "big"))


async def _answer(writer: asyncio.StreamWriter, status: str, text: str) -> None:
    # Most programs print the status line and not the body, so the reason goes into both.
    body = f"{text}\n".encode()
    writer.write(f"HTTP/1.1 {status} {text}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
    await writer.drain()


async def _target(reader: asyncio.StreamReader) -> tuple[str, int]:
    head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
    method, _, rest = head.split("\r\n", 1)[0].partition(" ")
    target = rest.split(" ")[0]
    if method != "CONNECT":
        raise Blocked("only https connections are allowed")
    parsed = policy.parse_target(target)
    if parsed is None:
        raise Blocked("connections to IP addresses are not allowed")
    return parsed


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    session, upstream = "?", None
    try:
        async with asyncio.timeout(HEAD_SECONDS):
            hello = json.loads(await reader.readline())
            session, extra = str(hello["session"])[:64], [policy.clean_host(h) for h in hello["allow"]]
            host, port = await _target(reader)
        if not policy.allowed(host, port, extra):
            raise Blocked(f"{host}{'' if port == 443 else f':{port}'} is not on this project's list of allowed sites")
        upstream_reader, upstream = await _connect(host, port)
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        if port == 443:
            async with asyncio.timeout(HEAD_SECONDS):
                record = await _first_record(reader)
            if policy.server_name(record) != host:
                log.warning("session %s: blocked a connection to %s that was for another site", session, host)
                return
            upstream.write(record)
        await asyncio.gather(_pump(reader, upstream), _pump(upstream_reader, writer))
    except Blocked as exc:
        log.warning("session %s: blocked: %s", session, exc)
        await _quietly(_answer(writer, "403", f"Blocked by MPM: {exc}"))
    except ConnectionError as exc:
        await _quietly(_answer(writer, "502", f"MPM proxy: {exc}") if upstream is None else None)
    except (OSError, TimeoutError, ValueError, KeyError, TypeError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass  # hung up, too slow, or not a request: nothing useful to answer
    finally:
        for stream in (upstream, writer):
            if stream is not None:
                stream.close()


async def _quietly(answer) -> None:
    if answer is not None:
        try:
            await answer
        except OSError:
            pass


async def serve(path: str = SOCKET) -> asyncio.Server:
    if os.path.exists(path):
        os.unlink(path)  # left by the previous container
    slots = asyncio.Semaphore(MAX_CONNECTIONS)

    async def limited(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with slots:
            await handle(reader, writer)

    server = await asyncio.start_unix_server(limited, path, limit=MAX_HEAD)
    os.chmod(path, 0o666)  # relays run as another user; only they have the folder
    return server


async def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(levelname)s: %(message)s")
    server = await serve()
    log.info("egress proxy ready: %d package sites", len(policy.PACKAGE_HOSTS))
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
