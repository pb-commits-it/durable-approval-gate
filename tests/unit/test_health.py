"""Health reports the tick against the configured interval, and containment without failing on it."""

from __future__ import annotations

import time
from pathlib import Path

from approval_gate.containment import Containment
from approval_gate.coordinator import Coordinator
from approval_gate.health import Health
from tests.fakes import InProcessSupervisor


async def test_staleness_follows_the_tick_interval_and_containment_is_reported(tmp_path: Path) -> None:
    c = Coordinator(tmp_path / "state", supervisor=InProcessSupervisor())
    c.open()
    try:
        slow = Health(c, tmp_path, tick_interval_s=300, containment=Containment(None, "not delegated"))
        slow.last_tick = time.monotonic() - 200
        status, body = await slow.report()
        assert body["checks"]["tick"] == "ok" and body["checks"]["containment"] == "unavailable"
        assert status == 200  # containment is a preference: reported, never a failure
        fast = Health(c, tmp_path, tick_interval_s=60)
        fast.last_tick = time.monotonic() - 200
        status, body = await fast.report()
        assert body["checks"]["tick"] == "stale" and status == 503 and "containment" not in body["checks"]
    finally:
        await c.stop()
