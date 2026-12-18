"""Development stand-in backend for the console: the real API with the in-process supervisor stand-in.

macOS has no pidfd, so the real coordinator starts no workers there and nothing settles (ADR 0005, 0013). For
developing the console and running its consistency checks on such a system, this wires ``tests.fakes``'s
``InProcessSupervisor`` in place of the real supervisor. It starts no processes: its "workers" are tasks in this event
loop that call the same ``Ledger.settle_next``. Kills and restarts here are not process control.

It is never shipped and ``serve.py`` never uses it. Every HTML page it serves carries a visible banner,
"Development stand-in: no real processes", and evidence taken from it is labelled as such (ADR 0018).

Usage (from the repository root, loopback only)::

    uv run --locked python web/tools/dev_backend.py --listen 127.0.0.1:8718 --origin http://localhost:8718 \\
        --web-dir web/dist --state-dir "$(mktemp -d)" --localhost-cookie-without-secure
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # for tests.fakes; the package itself comes from the project environment

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from starlette.types import ASGIApp, Message, Receive, Scope, Send  # noqa: E402

from approval_gate import session  # noqa: E402
from approval_gate.app import Settings, create_app  # noqa: E402
from approval_gate.coordinator import Coordinator  # noqa: E402
from approval_gate.health import Health  # noqa: E402
from approval_gate.serve import loopback  # noqa: E402
from tests.fakes import InProcessSupervisor  # noqa: E402

BANNER_TEXT = "Development stand-in: no real processes"
BANNER = (
    '<aside class="dev-standin" aria-label="Development stand-in"'
    ' style="margin:0;padding:8px 16px;background:#5f4700;color:#fff;'
    'font:600 14px/1.3 system-ui,sans-serif;text-align:center;letter-spacing:.02em">'
    f"{BANNER_TEXT}. Workers here are in-process stand-ins (tests/fakes.py);"
    " kill and restart are not process control.</aside>"
)


class Banner:
    """Insert the stand-in banner at the top of every HTML page this server sends."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start: Message | None = None
        chunks: list[bytes] = []

        async def capture(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                headers = dict(message.get("headers") or [])
                if not headers.get(b"content-type", b"").startswith(b"text/html"):
                    await send(message)
                    return
                start = message
                return
            if start is None:
                await send(message)
                return
            chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = b"".join(chunks)
            at = body.find(b">", body.find(b"<body")) + 1
            body = body[:at] + BANNER.encode() + body[at:]
            headers = [(k, v) for k, v in start.get("headers") or [] if k.lower() != b"content-length"]
            headers.append((b"content-length", str(len(body)).encode()))
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, capture)


def build(ns: argparse.Namespace) -> uvicorn.Config:
    host, _, port = ns.listen.rpartition(":")
    if not loopback(host):
        raise SystemExit("refusing to listen on a non-loopback address")
    supervisor = InProcessSupervisor()
    coordinator = Coordinator(ns.state_dir, supervisor=supervisor)  # type: ignore[arg-type]
    supervisor.on_exit = coordinator.on_worker_exit
    coordinator.open()
    authority = session.build(ns.state_dir, origin=ns.origin, secure_cookie=not ns.localhost_cookie_without_secure)
    health = Health(coordinator, ns.state_dir, None, (), tick_interval_s=60)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        for problem in await coordinator.reconcile():
            print(f"reconcile: {problem}", file=sys.stderr)
        try:
            yield
        finally:
            await coordinator.stop()
            authority.close()

    settings = Settings(origin=ns.origin, web_dir=ns.web_dir, pidfd_available=True)
    app = create_app(settings, coordinator, authority, health, lifespan=lifespan)
    print(f"{BANNER_TEXT}: serving on http://{ns.listen} (loopback only)", file=sys.stderr)
    return uvicorn.Config(
        Banner(app), host=host, port=int(port), lifespan="on", access_log=False, log_level="warning", workers=1
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=f"{BANNER_TEXT}. The console's API with in-process worker stand-ins.")
    p.add_argument("--state-dir", type=Path, required=True)
    p.add_argument("--origin", required=True)
    p.add_argument("--listen", required=True, help="HOST:PORT on a loopback address")
    p.add_argument("--web-dir", type=Path, required=True)
    p.add_argument("--localhost-cookie-without-secure", action="store_true")
    ns = p.parse_args(argv)
    uvicorn.Server(build(ns)).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
