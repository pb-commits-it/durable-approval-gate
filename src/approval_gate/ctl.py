"""The control socket (D8): the timer's oneshot writes one fixed message; the coordinator does the work.

Only a peer with the service's own uid is accepted, checked with ``SO_PEERCRED`` (Linux). Where the kernel has no
``SO_PEERCRED`` the socket refuses to start rather than accept an unauthenticated tick.
"""

from __future__ import annotations

import asyncio
import os
import socket
import struct
from collections.abc import Awaitable, Callable
from pathlib import Path

TICK = b"tick v1\n"
_CRED = struct.Struct("3i")


class PeerCredUnavailable(RuntimeError):
    pass


def peer_uid(sock: socket.socket) -> int:
    opt = getattr(socket, "SO_PEERCRED", None)
    if opt is None:
        raise PeerCredUnavailable("SO_PEERCRED is not available on this system")
    _pid, uid, _gid = _CRED.unpack(sock.getsockopt(socket.SOL_SOCKET, opt, _CRED.size))
    return int(uid)


async def serve(path: Path, on_tick: Callable[[], Awaitable[object]]) -> asyncio.Server:
    """Listen on ``path`` (mode 0600). Each connection may deliver exactly one tick."""
    if getattr(socket, "SO_PEERCRED", None) is None:
        raise PeerCredUnavailable("SO_PEERCRED is not available on this system")
    expected_uid = os.getuid()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            sock = writer.get_extra_info("socket")
            if sock is None or peer_uid(sock) != expected_uid:
                return
            data = await asyncio.wait_for(reader.read(len(TICK) + 1), timeout=2)
            if data != TICK:
                writer.write(b"refused\n")
                return
            await on_tick()
            writer.write(b"ok\n")
            await writer.drain()
        finally:
            writer.close()

    if path.exists():
        path.unlink()
    server = await asyncio.start_unix_server(handle, path=str(path))
    os.chmod(path, 0o600)
    return server


def send_tick(path: Path, timeout_s: float = 30) -> bool:
    """The oneshot side: write the fixed tick message and report whether the coordinator acknowledged it."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout_s)
        s.connect(str(path))
        s.sendall(TICK)
        return s.recv(16) == b"ok\n"
