"""Runs next to one sandbox:  python -m app.egress.relay

Connects the sandbox's localhost to the proxy's Unix socket and says which session is calling; nothing in the
sandbox can change that. Prints a JSON line for every blocked request, which MPM adds to the command's output.
"""

from __future__ import annotations

import asyncio
import json
import os
import time

from app.egress import PORT, SOCKET

CHUNK = 64 * 1024
MAX_CONNECTIONS = 128  # so that one sandbox can't use up the proxy


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except OSError:
        writer.close()


def report(first: bytes) -> None:
    status = first.split(b"\r\n", 1)[0].decode("latin-1")
    if status.startswith("HTTP/1.1 403 Blocked by MPM: "):
        print(json.dumps({"at": time.time(), "blocked": status.split(": ", 1)[1][:300]}), flush=True)


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, hello: bytes, path: str = SOCKET) -> None:
    try:
        proxy_reader, proxy_writer = await asyncio.open_unix_connection(path)
    except OSError:
        writer.write(b"HTTP/1.1 502 MPM's network proxy isn't running\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        writer.close()
        return
    try:
        proxy_writer.write(hello)
        sending = asyncio.create_task(_pump(reader, proxy_writer))
        first = await proxy_reader.read(CHUNK)
        report(first)
        writer.write(first)
        await _pump(proxy_reader, writer)
        sending.cancel()
    except OSError:
        pass
    finally:
        proxy_writer.close()
        writer.close()


async def main() -> None:
    hello = json.dumps({"session": os.environ["MPM_EGRESS_SESSION"], "allow": json.loads(os.environ["MPM_EGRESS_ALLOW"])}).encode() + b"\n"
    slots = asyncio.Semaphore(MAX_CONNECTIONS)

    async def limited(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with slots:
            await handle(reader, writer, hello)

    server = await asyncio.start_server(limited, "127.0.0.1", PORT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
