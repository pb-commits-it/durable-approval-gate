"""The control socket (D8): the timer's oneshot writes one fixed message; the coordinator does the work.

Only a peer with the service's own uid is accepted, checked with ``SO_PEERCRED`` (Linux). Where the kernel has no
``SO_PEERCRED`` the socket refuses to start rather than accept an unauthenticated tick. A stream socket isn't
message-framed, so the client half-closes after its message and the server reads to end of input (bounded).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import struct
from collections.abc import Awaitable, Callable
from pathlib import Path

TICK = b"tick v1\n"
_CRED = struct.Struct("3i")
READ_TIMEOUT_S = 2.0


class PeerCredUnavailable(RuntimeError):
    pass


def peer_uid(sock: socket.socket) -> int:
    opt = getattr(socket, "SO_PEERCRED", None)
    if opt is None:
        raise PeerCredUnavailable("SO_PEERCRED is not available on this system")
    _pid, uid, _gid = _CRED.unpack(sock.getsockopt(socket.SOL_SOCKET, opt, _CRED.size))
    return int(uid)


async def _read_message(reader: asyncio.StreamReader) -> bytes:
    data = b""
    while len(data) <= len(TICK):
        chunk = await reader.read(len(TICK) + 1 - len(data))
        if not chunk:
            break
        data += chunk
    return data


async def serve(
    path: Path,
    on_tick: Callable[[], Awaitable[object]],
    *,
    uid_of: Callable[[socket.socket], int] = peer_uid,
) -> asyncio.Server:
    """Listen on ``path`` (mode 0600 from creation). Each connection may deliver exactly one tick."""
    if uid_of is peer_uid and getattr(socket, "SO_PEERCRED", None) is None:
        raise PeerCredUnavailable("SO_PEERCRED is not available on this system")
    expected_uid = os.getuid()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            sock = writer.get_extra_info("socket")
            if sock is None or uid_of(sock) != expected_uid:
                return
            data = await asyncio.wait_for(_read_message(reader), timeout=READ_TIMEOUT_S)
            if data != TICK:
                writer.write(b"refused\n")
                await writer.drain()
                return
            await on_tick()
            writer.write(b"ok\n")
            await writer.drain()
        except (TimeoutError, OSError):
            return  # a slow, broken or vanished client gets no tick; the timer tries again next time
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    if path.is_symlink() or path.exists():
        path.unlink()
    old = os.umask(0o177)  # the socket is created 0600, never briefly wider
    try:
        server = await asyncio.start_unix_server(handle, path=str(path))
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    return server


def send_tick(path: Path, timeout_s: float = 30) -> bool:
    """The oneshot side: write the fixed tick message and report whether the coordinator acknowledged it."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout_s)
        s.connect(str(path))
        s.sendall(TICK)
        s.shutdown(socket.SHUT_WR)
        reply = b""
        while len(reply) < 16:
            chunk = s.recv(16 - len(reply))
            if not chunk:
                break
            reply += chunk
        return reply == b"ok\n"
