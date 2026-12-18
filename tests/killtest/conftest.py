"""Kill-test harness: a real coordinator and pidfd supervisor running the test build of the worker (Linux only).

Every test carries ``@pytest.mark.killtest(case=..., title=..., expected=...)`` and writes one
``approval-gate.killtest.v1`` receipt (to ``$KILLTEST_RECEIPTS``) with its observations and its outcome, pass or
fail. A failed run's receipt is written too: the proof page keeps failed runs, and it carries a ``diagnostics``
observation (worker runs, exits, and each worker's stderr tail; see ``diagnostics.py``).
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import AsyncIterator, Callable, Generator
from pathlib import Path
from typing import Any

import pytest

from approval_gate import db
from approval_gate.coordinator import Coordinator, Sandbox
from approval_gate.ledger import Ledger, utc_now
from approval_gate.supervisor import Supervisor
from tests.killtest import diagnostics
from tests.killtest.receipts import Receipt

ROOT = Path(__file__).resolve().parents[2]
STACKS_AFTER_S = 10
"""A worker still running this long dumps its threads' stacks to its stderr file, and again at each interval after
that. It is under ``reached``'s 20 s wait, so a stuck worker's stack is in the failed receipt."""


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Generator[None, Any, None]:
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"rep_{rep.when}", rep)


class Harness:
    def __init__(self, state: Path, receipt: Receipt) -> None:
        self.state = state
        self.marks = state / "marks"
        self.marks.mkdir(parents=True, exist_ok=True)
        self.pause_file = state / "pause"
        self.fail_file = state / "fail"
        self.worker_stderr = state / "workers"
        self.receipt = receipt
        self.coordinators: list[Coordinator] = []

    def env(self) -> dict[str, str]:
        return {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": str(ROOT),
            "KILLTEST_DIR": str(self.marks),
            "KILLTEST_PAUSE_FILE": str(self.pause_file),
            "KILLTEST_FAIL_FILE": str(self.fail_file),
            "KILLTEST_STDERR_DIR": str(self.worker_stderr),
            "KILLTEST_STACKS_AFTER_S": str(STACKS_AFTER_S),
        }

    def coordinator(self, *, demo_slots: int = 4, recovery_slots: int = 2, exit_timeout_ms: int = 5_000) -> Coordinator:
        sup = Supervisor(
            demo_slots=demo_slots,
            recovery_slots=recovery_slots,
            exit_timeout_ms=exit_timeout_ms,
            worker_argv=(sys.executable, "-m", "tests.killtest.paused_worker"),
            worker_env=self.env(),
        )
        c = Coordinator(self.state / "service", supervisor=sup, drain_backoff_ms=50, checkpoint_retry_ms=50)
        sup.on_exit = c.on_worker_exit  # wired as in production
        c.open()
        self.coordinators.append(c)
        return c

    def pause(self, point: str | None) -> None:
        if point is None:
            self.pause_file.unlink(missing_ok=True)
        else:
            self.pause_file.write_text(point)

    async def reached(self, point: str, seconds: float = 20) -> str:
        marker = self.marks / f"{point}.reached"
        await until(marker.exists, seconds, f"pause point {point}")
        action = marker.read_text()
        marker.unlink()
        self.receipt.observe("pause_point_reached", point=point, action_id=action or None)
        return action

    def approve(self, c: Coordinator, s: Sandbox, action_id: str | None = None, *, min_cents: int = 50_000) -> str:
        """Approve a Waiting action (the first at or above ``min_cents`` unless named); record the acknowledgement."""
        with c.open_ledger(s.sandbox_id, s.active_generation) as led:
            a = (
                led.action(action_id)
                if action_id
                else next(x for x in led.actions(state="Waiting") if x.amount_cents >= min_cents)
            )
            assert a is not None
            d = led.approve(a.action_id, generation=s.active_generation, payload_digest=a.payload_digest, now=utc_now())
        self.receipt.observe("approve_response", action_id=a.action_id, outcome=d.outcome, state=d.action.state)
        if d.outcome == "approved":
            self.receipt.acknowledged.append(a.action_id)
        c.wake(s)
        return a.action_id

    def diagnose(self) -> None:
        """Record what the workers and ledgers looked like, for a run that failed."""
        try:
            found = diagnostics.collect(self.coordinators, self.worker_stderr)
        except Exception as exc:  # never let the diagnostics hide the failure they describe
            found = {"error": f"{type(exc).__name__}: {exc}"}
        self.receipt.observe("diagnostics", **found)

    def check(self, c: Coordinator, s: Sandbox, generation: int | None = None, *, drained: bool = False) -> None:
        with c.open_ledger(s.sandbox_id, generation or s.active_generation) as led:
            problems = led.invariants(drained=drained, acknowledged=self.receipt.acknowledged)
            totals = led.totals()
            with db.read(led.conn):
                runs = [dict(r) for r in led.conn.execute("SELECT * FROM worker_run ORDER BY worker_run_id")]
        self.receipt.observe("invariants", drained=drained, violations=problems, totals=totals, worker_runs=runs)
        self.receipt.invariant_violations += problems
        assert problems == []


async def until(cond: Callable[[], bool], seconds: float = 20, what: str = "condition") -> None:
    deadline = time.monotonic() + seconds
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.02)


def approved_left(c: Coordinator, s: Sandbox, g: int | None = None) -> int:
    with Ledger.open(c.ledger_path(s.sandbox_id, g or s.active_generation)) as led:
        return led.approved_count()


@pytest.fixture
async def harness(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Harness]:
    mark = request.node.get_closest_marker("killtest")
    assert mark is not None, "every kill test names its case"
    receipt = Receipt(state_dir=tmp_path, **mark.kwargs)
    h = Harness(tmp_path, receipt)
    try:
        yield h
    finally:
        rep = getattr(request.node, "rep_call", None)
        call_failed = rep is None or not rep.passed
        if call_failed:
            h.diagnose()  # before the stop below kills the workers
        teardown_errors: list[str] = []
        for c in h.coordinators:
            if c._conn is not None:
                try:
                    await c.stop()
                except Exception as exc:
                    teardown_errors.append(f"teardown: {type(exc).__name__}: {exc}")
        if teardown_errors and not call_failed:
            h.diagnose()
        passed = not call_failed and not teardown_errors
        error = None
        if not passed:
            parts = [str(rep.longrepr)[-2000:] if rep is not None and not rep.passed else "", *teardown_errors]
            error = "\n".join(p for p in parts if p) or "setup failed"
        receipt.write("pass" if passed else "fail", error)
        if teardown_errors:
            raise AssertionError("; ".join(teardown_errors))
