"""The overview hero's example run (web/src/lib/hero-path.json), replayed against the service.

The hero shows one example run's numbers: its ledger, the queue, what is held, the kills, and the entry and balance
its credit posts as. This test takes exactly those steps through API v1 and checks every value the file gives, so
the hero can't drift from the service: if the seed or the service changes, this fails. Workers here are the
in-process stand-in, as in the other contract tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from approval_gate import config
from approval_gate.ledger import Ledger
from tests.contract.conftest import Stack

pytestmark = pytest.mark.asyncio

PATH = Path(__file__).resolve().parents[2] / "web/src/lib/hero-path.json"
HERO: dict[str, Any] = json.loads(PATH.read_text(encoding="utf-8"))


async def digest(s: Stack, action_id: str) -> str:
    rows = (await s.get("/actions")).json()["actions"]
    return str(next(a["payload_digest"] for a in rows if a["action_id"] == action_id))


async def take(s: Stack, step: dict[str, str]) -> None:
    do = step["do"]
    if do == "start_worker":
        r = await s.post("/demo-lease")
        assert r.status_code == 200, r.text
    elif do == "approve":
        r = await s.post(
            f"/actions/{step['action']}/approve", {"generation": 1, "payload_digest": await digest(s, step["action"])}
        )
        assert r.status_code == 200 and r.json()["outcome"] == "approved", r.text
    elif do == "reject":
        r = await s.post(f"/actions/{step['action']}/reject", {"generation": 1})
        assert r.status_code == 200, r.text
    elif do == "kill":
        r = await s.post("/worker/kill")
        assert r.status_code == 202, r.text
    elif do == "restart":
        r = await s.post("/worker/restart")
        assert r.status_code == 202, r.text
    else:
        raise AssertionError(f"unknown step {do!r}")


async def readouts(s: Stack) -> dict[str, Any]:
    ledger = (await s.get("/ledger")).json()
    totals = ledger["totals"]
    worker = (await s.get("/worker")).json()
    sandbox_id = (await s.get("/sandbox")).json()["sandbox_id"]
    with Ledger.open(s.coordinator.ledger_path(sandbox_id, 1)) as led:
        events: list[dict[str, Any]] = []
        while page := led.events(after=events[-1]["seq"] if events else 0):
            events += page
    kills = sum(1 for e in events if e["kind"] == "worker.exited" and e["detail"]["exit_signal"] == 9)
    killed = worker["last_exit"] is not None and worker["last_exit"]["exit_signal"] == 9
    return {
        "worker": "running" if worker["worker"] is not None else "killed" if killed else "none",
        "queue": totals["states"]["Waiting"],
        "held": totals["states"]["Approved"],
        "ledger_entries": totals["ledger_entries"],
        "ledger_total_cents": totals["ledger_total_cents"],
        "kills": kills,
        "entries": ledger["entries"],
    }


async def test_the_hero_example_run_gives_the_hero_numbers(stack: Stack) -> None:
    assert HERO["schema"] == "approval-gate.hero-path.v1"
    assert HERO["threshold_cents"] == config.THRESHOLD_CENTS
    await stack.start()
    for step in HERO["setup"]:
        await take(stack, step)

    before = HERO["before"]
    now = await readouts(stack)
    assert [
        {k: e[k] for k in ("entry_no", "action_id", "account_id", "amount_cents")} for e in now["entries"]
    ] == before["ledger"]
    actions = {a["action_id"]: a for a in (await stack.get("/actions")).json()["actions"]}
    for group, state in (("conflicts", "DomainConflict"), ("rejected", "Rejected"), ("waiting", "Waiting")):
        listed = {a["action_id"] for a in before[group]}
        assert listed == {k for k, a in actions.items() if a["state"] == state}, group
        for a in before[group]:
            got = actions[a["action_id"]]
            assert (got["account_id"], got["amount_cents"]) == (a["account_id"], a["amount_cents"]), a["action_id"]
    assert HERO["credit"] in {a["action_id"] for a in before["waiting"]}

    for stage in HERO["stages"]:
        for step in stage["steps"]:
            await take(stack, step)
        now = await readouts(stack)
        want = dict(stage["expect"])
        posted = want.pop("posted", None)
        assert {k: now[k] for k in want} == want, stage["key"]
        if posted is not None:
            last = now["entries"][-1]
            assert {k: last[k] for k in posted} == posted, stage["key"]
