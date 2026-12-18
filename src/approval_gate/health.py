"""Aggregate health for ``/healthz`` (D9, platform ADR 008): 200 when healthy, 503 otherwise, no identifiers.

The coordinator reads its own state locally. Sibling services are reached only through nginx's private health
listener, ``/run/field-health/nginx.sock``, at ``/__field-health/<slug>``; none are configured until another
live project exists.
"""

from __future__ import annotations

import asyncio
import http.client
import shutil
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config
from .containment import Containment
from .coordinator import Coordinator
from .session import SessionAuthority, now_ms


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.unix_path)
        self.sock = sock


def sibling_ok(health_socket: Path, slug: str, timeout_s: float = 2.0) -> bool:
    """Blocking: call it off the event loop (``Health.report`` uses a thread)."""
    conn = _UnixHTTPConnection(str(health_socket), timeout_s)
    try:
        conn.request("GET", f"/__field-health/{slug}")
        return conn.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


@dataclass
class Health:
    coordinator: Coordinator
    state_dir: Path
    health_socket: Path | None = None
    siblings: tuple[str, ...] = ()
    tick_interval_s: int = 60
    authority: SessionAuthority | None = None
    containment: Containment | None = None
    last_tick: float | None = None
    started: float = field(default_factory=time.monotonic)

    async def report(self) -> tuple[int, dict[str, Any]]:
        """Run on the event loop's thread (it owns the coordinator's connection); sibling calls go to threads."""
        checks: dict[str, Any] = {}
        try:
            sandboxes = self.coordinator.sandboxes()
            checks["storage"] = "ok"
        except Exception:
            sandboxes = []
            checks["storage"] = "unavailable"
        statuses = [s.status for s in sandboxes]
        checks["sandboxes_open"] = statuses.count("open")
        checks["sandboxes_closing"] = statuses.count("closing")
        checks["breakers_open"] = statuses.count("breaker_open")
        checks["quarantined"] = statuses.count("quarantined")
        checks["alarms"] = len(self.coordinator.alarms)
        if self.containment is not None:
            # Reported, not a failure: worker cgroup leaves are a containment preference (ADR 0019).
            checks["containment"] = "ok" if self.containment.available else "unavailable"
        if self.authority is not None:
            try:  # a read of the session registry; a token that can't exist, so nothing is found or written
                self.authority.validate("health-check", now_ms())
                checks["sessions"] = "ok"
            except Exception:
                checks["sessions"] = "unavailable"
        free_mib = shutil.disk_usage(self.state_dir).free // (1024 * 1024)
        checks["disk"] = "ok" if free_mib >= config.DISK_HIGH_WATER.value else "high_water"
        stale_after = 2 * self.tick_interval_s
        if self.last_tick is None:
            checks["tick"] = "waiting" if time.monotonic() - self.started < stale_after else "stale"
        else:
            checks["tick"] = "ok" if time.monotonic() - self.last_tick < stale_after else "stale"
        if self.health_socket is not None and self.siblings:
            sock = self.health_socket
            results = await asyncio.gather(*(asyncio.to_thread(sibling_ok, sock, slug) for slug in self.siblings))
            for slug, ok in zip(self.siblings, results, strict=True):
                checks[f"sibling:{slug}"] = "ok" if ok else "unavailable"
        healthy = (
            checks["storage"] == "ok"
            and checks.get("sessions", "ok") == "ok"
            and checks["disk"] == "ok"
            and checks["tick"] in ("ok", "waiting")
            and checks["breakers_open"] == 0
            and checks["quarantined"] == 0
            and all(v == "ok" for k, v in checks.items() if k.startswith("sibling:"))
        )
        return (200 if healthy else 503), {"status": "ok" if healthy else "degraded", "checks": checks}
