"""The control socket and the tick oneshot. The kernel's SO_PEERCRED check runs on Linux only; elsewhere the peer
check is injected so the framing, refusals and exit codes are tested on any system."""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import stat
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from approval_gate import ctl, tick


@pytest.fixture
def short_dir() -> Iterator[Path]:
    d = Path(tempfile.mkdtemp(prefix="p07-ctl-", dir="/tmp"))  # AF_UNIX paths are short
    yield d
    shutil.rmtree(d, ignore_errors=True)


async def raw_send(path: Path, payload: bytes, *, half_close: bool = True) -> bytes:
    reader, writer = await asyncio.open_unix_connection(str(path))
    for byte in payload:  # one byte at a time: the server must not depend on one read
        writer.write(bytes([byte]))
        await writer.drain()
    if half_close:
        writer.write_eof()
    reply = await reader.read(16)
    writer.close()
    return reply


async def serve_with(path: Path, uid: int) -> tuple[asyncio.Server, list[int]]:
    ticks: list[int] = []

    async def on_tick() -> None:
        ticks.append(1)

    server = await ctl.serve(path, on_tick, uid_of=lambda s: uid)
    return server, ticks


async def test_a_valid_tick_split_across_reads_is_accepted(short_dir: Path) -> None:
    path = short_dir / "ctl.sock"
    server, ticks = await serve_with(path, os.getuid())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert await raw_send(path, ctl.TICK) == b"ok\n" and ticks == [1]
    server.close()


@pytest.mark.parametrize("payload", [b"", b"tick v2\n", b"tick v1\nextra", b"x" * 200])
async def test_anything_else_is_refused(short_dir: Path, payload: bytes) -> None:
    server, ticks = await serve_with(short_dir / "ctl.sock", os.getuid())
    reply = await raw_send(short_dir / "ctl.sock", payload)
    assert reply in (b"refused\n", b"") and ticks == []
    server.close()


async def test_another_uid_gets_nothing(short_dir: Path) -> None:
    server, ticks = await serve_with(short_dir / "ctl.sock", os.getuid() + 1)
    try:
        reply = await raw_send(short_dir / "ctl.sock", ctl.TICK)
    except (ConnectionResetError, BrokenPipeError):
        # The server closes without reading. Linux then resets the connection while the client is still
        # writing; macOS ends it with EOF. Either way the client gets no reply.
        reply = b""
    assert reply == b"" and ticks == []
    server.close()


async def test_a_stale_or_dangling_path_is_replaced(short_dir: Path) -> None:
    path = short_dir / "ctl.sock"
    path.symlink_to(short_dir / "nowhere")
    server, _ = await serve_with(path, os.getuid())
    assert path.exists() and not path.is_symlink()
    server.close()


@pytest.mark.skipif(sys.platform.startswith("linux"), reason="checks the case without SO_PEERCRED")
async def test_without_so_peercred_the_socket_refuses_to_start(short_dir: Path) -> None:
    async def nothing() -> None:
        return None

    with pytest.raises(ctl.PeerCredUnavailable):
        await ctl.serve(short_dir / "ctl.sock", nothing)


@pytest.mark.linux_only
async def test_the_kernel_peer_credential_check(short_dir: Path) -> None:
    ticks: list[int] = []

    async def on_tick() -> None:
        ticks.append(1)

    server = await ctl.serve(short_dir / "ctl.sock", on_tick)
    assert await asyncio.to_thread(ctl.send_tick, short_dir / "ctl.sock") is True and ticks == [1]
    a, b = socket.socketpair(socket.AF_UNIX)
    assert ctl.peer_uid(a) == os.getuid()
    a.close()
    b.close()
    server.close()


async def test_the_tick_command_exit_codes(short_dir: Path) -> None:
    path = short_dir / "ctl.sock"
    assert tick.main(["--socket", str(short_dir / "absent.sock")]) == 1
    server, ticks = await serve_with(path, os.getuid())
    assert await asyncio.to_thread(tick.main, ["--socket", str(path)]) == 0 and ticks == [1]
    server.close()
    refusing, _ = await serve_with(short_dir / "other.sock", os.getuid() + 1)
    assert await asyncio.to_thread(tick.main, ["--socket", str(short_dir / "other.sock")]) == 1
    refusing.close()
