"""Run the coordinator: API v1, the session authority, the supervisor, closure scheduling and health (D1).

Production (systemd socket activation, behind nginx)::

    python -m approval_gate.serve --state-dir /var/lib/field/durable-approval-gate \\
        --socket-activation --ctl /run/field/durable-approval-gate/ctl.sock \\
        --origin https://field.drbee.me --health-socket /run/field-health/nginx.sock

Local run (one machine, loopback only; see docs/walkthrough.md)::

    python -m approval_gate.serve --state-dir .state --listen 127.0.0.1:8707 \\
        --origin http://localhost:8707 --web-dir web/dist --self-tick 60

It refuses to listen on anything but a Unix socket or a loopback address. Before it admits any request it
reconciles every interrupted closure and creation (D6). Where pidfd is missing it still serves, and the worker
controls answer that they need Linux (no fallback).
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
import socket
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from types import FrameType

import uvicorn
from fastapi import FastAPI

from . import config, ctl, procinfo, runtime, session
from .app import Settings, Stopping, create_app
from .containment import Containment
from .coordinator import Coordinator
from .health import Health
from .supervisor import Supervisor


def sd_notify(message: str) -> bool:
    """Send a systemd notification if ``NOTIFY_SOCKET`` is set (Type=notify, watchdog). No dependency needed."""
    target = os.environ.get("NOTIFY_SOCKET")
    if not target:
        return False
    address = "\0" + target[1:] if target.startswith("@") else target
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.connect(address)
        s.sendall(message.encode())
    return True


SD_LISTEN_FDS_START = 3


def activated_socket() -> int:
    """The one listening socket systemd passed to this process (sd_listen_fds), or SystemExit."""
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise SystemExit("--socket-activation needs exactly one socket passed by systemd to this process")
    fd = SD_LISTEN_FDS_START
    sock = socket.socket(fileno=fd)
    if sock.family != socket.AF_UNIX:
        raise SystemExit("the activated socket is not a Unix socket")
    sock.detach()
    for name in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
        os.environ.pop(name, None)
    return fd


def bound_unix_socket(path: Path) -> int:
    """A Unix socket bound at ``path`` with mode 0660 from creation (group: nginx). Returns a detached fd that
    stays open for the server; a stale socket or a dangling symlink at ``path`` is replaced."""
    if path.is_symlink() or path.exists():
        path.unlink()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o117)
    try:
        sock.bind(str(path))
    except BaseException:
        sock.close()
        raise
    finally:
        os.umask(old)
    os.chmod(path, 0o660)
    return sock.detach()


class Server(uvicorn.Server):
    """Uvicorn's server, which also tells open event streams to end the moment a stop begins, so a stop (Ctrl-C,
    ``systemctl stop``) never waits on a browser tab. Anything still open after the grace period is cancelled."""

    def __init__(self, cfg: uvicorn.Config, stopping: Stopping) -> None:
        super().__init__(cfg)
        self.stopping = stopping

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        self.stopping.requested = True
        super().handle_exit(sig, frame)


def loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def seconds(least: int) -> Callable[[str], int]:
    """An argparse type: whole seconds, at least ``least``. A zero or negative tick interval would start health
    stale, so it is refused at the command line rather than served degraded."""

    def check(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of seconds") from None
        if value < least:
            raise argparse.ArgumentTypeError(f"{value} is less than {least}")
        return value

    return check


def parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run the durable approval gate's coordinator.")
    p.add_argument("--state-dir", type=Path, required=True)
    p.add_argument("--origin", required=True, help="the exact Origin every mutation must carry")
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument(
        "--socket-activation",
        action="store_true",
        help="serve on the Unix socket systemd passes in (field-durable-approval-gate.socket sets its owner and mode)",
    )
    where.add_argument("--uds", type=Path, help="serve on this Unix socket (behind nginx)")
    where.add_argument("--listen", help="serve on HOST:PORT; the host must be a loopback address")
    p.add_argument("--ctl", type=Path, help="control socket for the timer's tick (Linux, SO_PEERCRED)")
    p.add_argument(
        "--self-tick", type=seconds(0), default=0, help="local runs only: tick every N seconds in-process (0: off)"
    )
    p.add_argument(
        "--tick-interval",
        type=seconds(1),
        default=60,
        help="seconds between the timer's ticks; health goes stale after two intervals without one",
    )
    p.add_argument("--web-dir", type=Path, help="local runs only: serve the built console from here")
    p.add_argument("--health-socket", type=Path)
    p.add_argument("--sibling", action="append", default=[], help="another owner's health slug")
    p.add_argument(
        "--localhost-cookie-without-secure",
        action="store_true",
        help="local runs only, for browsers that refuse Secure cookies on http://localhost",
    )
    return p.parse_args(argv)


def build(ns: argparse.Namespace) -> tuple[FastAPI, uvicorn.Config]:
    rep = runtime.report()
    runtime.require(rep)
    try:
        procinfo.require_pidfd()
        pidfd = True
    except procinfo.PidfdUnavailable as exc:
        print(f"worker controls disabled: {exc}", file=sys.stderr)
        pidfd = False
    if ns.listen:
        host, _, port = ns.listen.rpartition(":")
        if not loopback(host):
            raise SystemExit("refusing to listen on a non-loopback address")
    elif ns.localhost_cookie_without_secure:
        raise SystemExit("--localhost-cookie-without-secure is for loopback runs only")
    if ns.localhost_cookie_without_secure and not ns.origin.startswith("http://localhost:"):
        raise SystemExit("--localhost-cookie-without-secure needs an http://localhost:<port> origin")

    containment = Containment.detect()
    containment.setup()
    if not containment.available:
        print(f"worker cgroup leaves unavailable: {containment.reason}", file=sys.stderr)
    supervisor = Supervisor(containment=containment)
    # Without pidfd no worker can start: nothing tries to drain, and nothing counts that as a drain failure.
    coordinator = Coordinator(ns.state_dir, supervisor=supervisor, workers_available=pidfd)
    supervisor.on_exit = coordinator.on_worker_exit
    coordinator.open()
    authority = session.build(ns.state_dir, origin=ns.origin, secure_cookie=not ns.localhost_cookie_without_secure)
    health = Health(
        coordinator,
        ns.state_dir,
        ns.health_socket,
        tuple(ns.sibling),
        tick_interval_s=ns.self_tick or ns.tick_interval,
        authority=authority,
        containment=containment,
    )

    async def tick() -> None:
        await coordinator.tick()
        await asyncio.to_thread(authority.sweep, session.now_ms())
        health.last_tick = asyncio.get_running_loop().time()

    @asynccontextmanager
    async def lifespan(served: FastAPI) -> AsyncIterator[None]:
        problems = await coordinator.reconcile()
        for problem in problems:
            print(f"reconcile: {problem}", file=sys.stderr)
        tasks: list[asyncio.Task[None]] = []
        server = await ctl.serve(ns.ctl, tick) if ns.ctl else None
        if ns.self_tick:

            async def self_tick() -> None:
                while True:
                    await asyncio.sleep(ns.self_tick)
                    await tick()

            tasks.append(asyncio.create_task(self_tick()))
        watchdog_usec = int(os.environ.get("WATCHDOG_USEC", "0"))
        if watchdog_usec:

            async def watchdog() -> None:
                while True:
                    await asyncio.sleep(watchdog_usec / 2_000_000)
                    _, body = await health.report()
                    if body["checks"]["storage"] == "ok":  # the watchdog proves the coordinator can still read state
                        sd_notify("WATCHDOG=1")

            tasks.append(asyncio.create_task(watchdog()))
        sd_notify("READY=1")
        try:
            yield
        finally:
            served.state.stopping.requested = True
            sd_notify("STOPPING=1")
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task
            if server is not None:
                server.close()
                await server.wait_closed()
            await coordinator.stop()
            authority.close()

    behind_nginx = ns.uds is not None or ns.socket_activation
    settings = Settings(
        origin=ns.origin, trust_forwarded_address=behind_nginx, web_dir=ns.web_dir, pidfd_available=pidfd
    )
    app = create_app(settings, coordinator, authority, health, lifespan=lifespan)
    common = dict(
        workers=1,
        lifespan="on",
        proxy_headers=False,
        server_header=False,
        date_header=False,
        access_log=False,
        log_level="info",
        timeout_graceful_shutdown=config.SHUTDOWN_GRACE.value,
    )
    if ns.socket_activation:
        return app, uvicorn.Config(app, fd=activated_socket(), **common)  # type: ignore[arg-type]
    if ns.uds:
        # The group (www-data, set by provisioning) is nginx's; nobody else can connect.
        return app, uvicorn.Config(app, fd=bound_unix_socket(ns.uds), **common)  # type: ignore[arg-type]
    host, _, port = ns.listen.rpartition(":")
    return app, uvicorn.Config(app, host=host, port=int(port), **common)  # type: ignore[arg-type]


def main(argv: list[str] | None = None) -> int:
    app, cfg = build(parse(argv))
    Server(cfg, app.state.stopping).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
