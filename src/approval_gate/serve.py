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
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from . import ctl, procinfo, runtime, session
from .app import Settings, create_app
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


def loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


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
    p.add_argument("--self-tick", type=int, default=0, help="local runs only: tick every N seconds in-process")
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
    if containment.available:
        containment.setup()
    else:
        print(f"worker cgroup leaves unavailable: {containment.reason}", file=sys.stderr)
    supervisor = Supervisor(containment=containment)
    coordinator = Coordinator(ns.state_dir, supervisor=supervisor)
    supervisor.on_exit = coordinator.on_worker_exit
    coordinator.open()
    authority = session.build(ns.state_dir, origin=ns.origin, secure_cookie=not ns.localhost_cookie_without_secure)
    health = Health(coordinator, ns.state_dir, ns.health_socket, tuple(ns.sibling), tick_interval_s=ns.self_tick or 60)

    async def tick() -> None:
        await coordinator.tick()
        await asyncio.to_thread(authority.sweep, session.now_ms())
        health.last_tick = asyncio.get_running_loop().time()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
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
                    _, body = health.report()
                    if body["checks"]["storage"] == "ok":  # the watchdog proves the coordinator can still read state
                        sd_notify("WATCHDOG=1")

            tasks.append(asyncio.create_task(watchdog()))
        sd_notify("READY=1")
        try:
            yield
        finally:
            sd_notify("STOPPING=1")
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task
            if server is not None:
                server.close()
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
    )
    if ns.socket_activation:
        return app, uvicorn.Config(app, fd=activated_socket(), **common)  # type: ignore[arg-type]
    if ns.uds:
        if ns.uds.exists():
            ns.uds.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(ns.uds))
        os.chmod(ns.uds, 0o660)  # group (www-data, set by provisioning) is nginx; nobody else
        return app, uvicorn.Config(app, fd=sock.fileno(), **common)  # type: ignore[arg-type]
    host, _, port = ns.listen.rpartition(":")
    return app, uvicorn.Config(app, host=host, port=int(port), **common)  # type: ignore[arg-type]


def main(argv: list[str] | None = None) -> int:
    _, cfg = build(parse(argv))
    uvicorn.Server(cfg).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
