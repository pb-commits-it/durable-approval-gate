"""Write the console's test fixture: one visitor's walk through API v1, with the events and the API's own totals.

It drives the real app in process (as ``tests/contract`` does) with the in-process supervisor stand-in, so workers here
are not processes. The events are read with ``Ledger.events``, the same read the event stream sends as ``data:``, with
the generation added as the stream adds it. The fixture's ``totals`` come from ``GET api/v1/ledger`` at the same
sequence number, so the console's fold can be checked against the API's own snapshot (``web/test/model.test.ts``).

Usage (from the repository root): ``uv run --locked python web/tools/capture_events_fixture.py <out.json>``
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from approval_gate import session  # noqa: E402
from approval_gate.app import API, Settings, create_app  # noqa: E402
from approval_gate.coordinator import Coordinator  # noqa: E402
from approval_gate.health import Health  # noqa: E402
from approval_gate.ledger import Ledger  # noqa: E402
from tests.fakes import InProcessSupervisor  # noqa: E402

ORIGIN = "http://localhost:8718"


async def scenario(state: Path) -> dict[str, Any]:
    sup = InProcessSupervisor()
    coord = Coordinator(state, supervisor=sup)  # type: ignore[arg-type]
    sup.on_exit = coord.on_worker_exit
    coord.open()
    auth = session.build(state, origin=ORIGIN, secure_cookie=False)
    app = create_app(Settings(origin=ORIGIN), coord, auth, Health(coord, state))
    steps: list[dict[str, Any]] = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as c:

        async def post(path: str, body: Any = None) -> httpx.Response:
            url = path if path.startswith("/session") else f"{API}{path}"
            r = await c.post(url, json=body, headers={"Origin": ORIGIN})
            steps.append({"post": path, "status": r.status_code, "error": r.json().get("error")})
            return r

        async def digest(action_id: str) -> str:
            rows = (await c.get(f"{API}/actions")).json()["actions"]
            return str(next(a["payload_digest"] for a in rows if a["action_id"] == action_id))

        await post("/session/")
        sandbox = (await post("/sandbox")).json()
        await post("/demo-lease")
        await post("/worker/kill")
        await post("/actions/A-1042/approve", {"generation": 1, "payload_digest": await digest("A-1042")})
        await post("/worker/restart")
        await post("/actions/A-1041/reject", {"generation": 1})
        await post("/actions", {"client_request_id": "ticket-fixture-16", "run_id": "R-16", "step": 1})
        await post("/actions", {"client_request_id": "ticket-fixture-12", "run_id": "R-12", "step": 1})
        await post("/worker/kill")
        await post("/actions/A-1045/approve", {"generation": 1, "payload_digest": await digest("A-1045")})
        totals = (await c.get(f"{API}/ledger")).json()["totals"]
        actions = (await c.get(f"{API}/actions")).json()["actions"]
        worker = (await c.get(f"{API}/worker")).json()
    with Ledger.open(coord.ledger_path(sandbox["sandbox_id"], 1)) as led:
        events: list[dict[str, Any]] = []
        while True:
            page = led.events(after=events[-1]["seq"] if events else 0)
            if not page:
                break
            events += [{**row, "generation": 1} for row in page]
    await coord.stop()
    auth.close()
    return {
        "about": "API v1 walk with the in-process supervisor stand-in (no processes); see capture_events_fixture.py",
        "steps": steps,
        "events": events,
        "totals": totals,
        "actions": actions,
        "worker": {k: worker[k] for k in ("lease", "controls")},
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python web/tools/capture_events_fixture.py <out.json>")
        return 1
    with tempfile.TemporaryDirectory(prefix="p07-fixture-") as tmp:
        data = asyncio.run(scenario(Path(tmp)))
    Path(args[0]).write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"PASS: wrote {args[0]} ({len(data['events'])} events)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
