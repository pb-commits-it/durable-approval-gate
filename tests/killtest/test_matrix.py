"""The kill-test matrix (architecture section 8): K1-K5, R1-R7, N1-N4 and lifecycle, on Linux with real pidfds.

Each test drives the real coordinator and supervisor, kills real worker processes with SIGKILL through their
pidfds, and checks the section 8 SQL invariants. Each writes an ``approval-gate.killtest.v1`` receipt.
"""

from __future__ import annotations

import asyncio
import os
import signal
from pathlib import Path
from typing import Any

import pytest

from approval_gate import procinfo
from approval_gate.coordinator import Coordinator, LeaseRefused, Sandbox, _plus
from approval_gate.ledger import GenerationClosed, Ledger, utc_now
from approval_gate.supervisor import ExitNotObserved, NoLiveWorker, PidfdUnavailable, Supervisor
from tests.killtest.conftest import Harness, approved_left, until

pytestmark = pytest.mark.linux_only


def sup(c: Coordinator) -> Supervisor:
    assert isinstance(c.supervisor, Supervisor)
    return c.supervisor


async def ready_demo(h: Harness, c: Coordinator, session: str = "visitor") -> Sandbox:
    """A sandbox whose seed approvals are already settled, with a running (unpaused) demo worker."""
    s, _ = await c.create_sandbox(session)
    await c.wait_closure(s.sandbox_id)  # the seed's recovery drain has finished and exited
    await c.start_demo(s)
    await until(lambda: approved_left(c, s) == 0, what="seed approvals to settle")
    return s


async def restart_with(h: Harness, c: Coordinator, s: Sandbox, point: str | None) -> None:
    h.pause(point)
    child = await c.restart(s)
    h.receipt.observe(
        "worker_started", pid=child.pid, start_ticks=child.start_ticks, instance=child.instance_id, paused_at=point
    )


async def kill(h: Harness, c: Coordinator, s: Sandbox) -> None:
    exit_ = await c.kill(s)
    h.receipt.observe(
        "worker_killed",
        pid=exit_.pid,
        start_ticks=exit_.start_ticks,
        signal=exit_.signal,
        code=exit_.code,
        instance=exit_.instance_id,
    )
    assert exit_.signal == signal.SIGKILL


def state_of(c: Coordinator, s: Sandbox, action_id: str) -> str:
    with c.open_ledger(s.sandbox_id, s.active_generation) as led:
        a = led.action(action_id)
        assert a is not None
        return a.state


def killed_run_has_signal_9(c: Coordinator, s: Sandbox) -> None:
    with c.open_ledger(s.sandbox_id, s.active_generation) as led:
        exits = [r[0] for r in led.conn.execute("SELECT exit_signal FROM worker_run WHERE exited_at IS NOT NULL")]
    assert 9 in exits


# ---- K: kill points ---------------------------------------------------------------------------------------------


@pytest.mark.killtest(case="K1", title="Kill during Waiting", expected="settled")
async def test_k1_kill_during_waiting(harness: Harness) -> None:
    c = harness.coordinator()
    s = await ready_demo(harness, c)
    await kill(harness, c, s)
    killed_run_has_signal_9(c, s)
    action = harness.approve(c, s)
    assert state_of(c, s, action) == "Approved"  # held: no worker is running
    await restart_with(harness, c, s, None)
    await until(lambda: approved_left(c, s) == 0, what="held approval to settle")
    assert state_of(c, s, action) == "Applied"
    harness.check(c, s, drained=True)


@pytest.mark.parametrize(
    "point",
    [
        pytest.param(
            "apply.before_begin",
            marks=pytest.mark.killtest(
                case="K2", title="Kill after the approval commit, before settlement begins", expected="settled"
            ),
        ),
        pytest.param(
            "apply.before_commit",
            marks=pytest.mark.killtest(case="K3", title="Kill at apply.before_commit", expected="settled"),
        ),
        pytest.param(
            "apply.after_commit",
            marks=pytest.mark.killtest(
                case="K4", title="Kill at apply.after_commit, before the response", expected="settled"
            ),
        ),
    ],
)
async def test_k2_k3_k4_kill_around_the_settlement_commit(harness: Harness, point: str) -> None:
    c = harness.coordinator()
    s = await ready_demo(harness, c)
    await kill(harness, c, s)
    await restart_with(harness, c, s, point)
    action = harness.approve(c, s)
    await harness.reached(point)
    await kill(harness, c, s)
    with c.open_ledger(s.sandbox_id, 1) as led:
        receipts = led.conn.execute("SELECT COUNT(*) FROM receipt WHERE action_id = ?", (action,)).fetchone()[0]
        entries = led.conn.execute("SELECT COUNT(*) FROM ledger_entry WHERE action_id = ?", (action,)).fetchone()[0]
    harness.receipt.observe("after_kill", action_id=action, receipts=receipts, ledger_entries=entries)
    assert (receipts, entries) == ((1, 1) if point == "apply.after_commit" else (0, 0))
    harness.check(c, s)
    await restart_with(harness, c, s, None)
    await until(lambda: approved_left(c, s) == 0, what="recovery")
    assert state_of(c, s, action) == "Applied"
    harness.check(c, s, drained=True)


@pytest.mark.killtest(
    case="K5", title="Full coordinator restart on the same database and generation", expected="settled"
)
async def test_k5_coordinator_restart(harness: Harness) -> None:
    c = harness.coordinator()
    s = await ready_demo(harness, c)
    await kill(harness, c, s)
    await restart_with(harness, c, s, "apply.before_begin")
    action = harness.approve(c, s)
    await harness.reached("apply.before_begin")
    path = c.ledger_path(s.sandbox_id, 1)
    await c.stop()  # every child is killed through its pidfd, as KillMode=control-group would
    harness.receipt.observe("coordinator_stopped")
    harness.pause(None)
    again = harness.coordinator()
    problems = await again.reconcile()
    harness.receipt.observe("reconciled", problems=problems)
    assert problems == []
    await again.wait_closure(s.sandbox_id)
    after = again.sandbox(s.sandbox_id)
    assert after is not None and after.active_generation == 1 and again.ledger_path(s.sandbox_id, 1) == path
    assert state_of(again, after, action) == "Applied"
    harness.check(again, after, drained=True)


# ---- R: races -----------------------------------------------------------------------------------------------------


@pytest.mark.killtest(case="R1", title="Two workers apply the same approvals", expected="settled")
async def test_r1_two_workers(harness: Harness) -> None:
    c = harness.coordinator()
    s, _ = await c.create_sandbox("visitor")
    await c.wait_closure(s.sandbox_id)
    for _ in range(5):
        harness.approve(c, s)
    _, drain = await asyncio.gather(
        c.start_demo(s), sup(c).spawn(s.sandbox_id, 1, "drain", c.ledger_path(s.sandbox_id, 1))
    )
    await until(lambda: approved_left(c, s) == 0, what="both workers to finish")
    await drain.exited
    with c.open_ledger(s.sandbox_id, 1) as led:
        by_worker = [
            dict(r) for r in led.conn.execute("SELECT worker_run_id, COUNT(*) AS n FROM receipt GROUP BY worker_run_id")
        ]
    harness.receipt.observe("receipts_by_worker", rows=by_worker)
    harness.check(c, s, drained=True)


@pytest.mark.killtest(case="R2", title="Double-click approve", expected="settled")
async def test_r2_double_click(harness: Harness) -> None:
    c = harness.coordinator()
    s, _ = await c.create_sandbox("visitor")
    with c.open_ledger(s.sandbox_id, 1) as led:
        a = next(x for x in led.actions(state="Waiting") if x.amount_cents >= 50_000)

    def click() -> str:
        with Ledger.open(c.ledger_path(s.sandbox_id, 1)) as led:
            return led.approve(a.action_id, generation=1, payload_digest=a.payload_digest, now=utc_now()).outcome

    outcomes = sorted(await asyncio.gather(asyncio.to_thread(click), asyncio.to_thread(click)))
    harness.receipt.observe("approve_responses", outcomes=outcomes)
    assert outcomes == ["approved", "repeat"]
    harness.receipt.acknowledged.append(a.action_id)
    with c.open_ledger(s.sandbox_id, 1) as led:
        assert (
            led.conn.execute("SELECT COUNT(*) FROM reservation WHERE action_id = ?", (a.action_id,)).fetchone()[0] == 1
        )
    await c.start_demo(s)
    await until(lambda: approved_left(c, s) == 0)
    harness.check(c, s, drained=True)


@pytest.mark.killtest(case="R3", title="Approve against reset on the old generation", expected="settled")
async def test_r3_approve_against_reset(harness: Harness) -> None:
    c = harness.coordinator()
    for i in range(10):
        s, _ = await c.create_sandbox(f"visitor-{i}")
        with c.open_ledger(s.sandbox_id, 1) as led:
            a = next(x for x in led.actions(state="Waiting") if x.amount_cents >= 50_000)

        def approve(s: Sandbox = s, digest: str = a.payload_digest, aid: str = a.action_id) -> str:
            try:
                with Ledger.open(c.ledger_path(s.sandbox_id, 1)) as led:
                    return led.approve(aid, generation=1, payload_digest=digest, now=utc_now()).outcome
            except GenerationClosed:
                return "refused: generation closed"

        outcome, _ = await asyncio.gather(asyncio.to_thread(approve), c.request_closure(s.sandbox_id, "reset"))
        await c.wait_closure(s.sandbox_id)
        harness.receipt.observe("race", sandbox=s.sandbox_id, action_id=a.action_id, approve=outcome)
        if outcome == "approved":
            harness.receipt.acknowledged.append(a.action_id)
        with c.open_ledger(s.sandbox_id, 1) as led:
            final = led.action(a.action_id)
            assert final is not None
            assert final.state == ("Applied" if outcome == "approved" else "Expired")
            problems = led.invariants(
                drained=True, acknowledged=harness.receipt.acknowledged[-1:] if outcome == "approved" else []
            )
        harness.receipt.invariant_violations += problems
        assert problems == []


def propose(c: Coordinator, s: Sandbox, request_id: str, op: str, line: str, account: str, cents: int) -> Any:
    from approval_gate.ledger import Proposal

    with c.open_ledger(s.sandbox_id, 1) as led:
        action, _ = led.propose(
            Proposal(request_id, f"R-{request_id}", f"T-{request_id}", op, account, line, cents), now=utc_now()
        )
    return action


async def race_two_approvals(harness: Harness, c: Coordinator, s: Sandbox, a: Any, b: Any) -> list[Any]:
    """Approve both at once from two connections; return both decisions."""

    def approve(x: Any) -> Any:
        with Ledger.open(c.ledger_path(s.sandbox_id, 1)) as led:
            return led.approve(x.action_id, generation=1, payload_digest=x.payload_digest, now=utc_now())

    decisions = list(await asyncio.gather(asyncio.to_thread(approve, a), asyncio.to_thread(approve, b)))
    for d in decisions:
        harness.receipt.observe(
            "approve_response",
            action_id=d.action.action_id,
            outcome=d.outcome,
            state=d.action.state,
            reason=d.action.reason,
        )
        if d.outcome == "approved":
            harness.receipt.acknowledged.append(d.action.action_id)
    return decisions


@pytest.mark.killtest(case="R4", title="Duplicate return reservation", expected="refused")
async def test_r4_duplicate_return(harness: Harness) -> None:
    c = harness.coordinator()
    s, _ = await c.create_sandbox("visitor")
    await c.wait_closure(s.sandbox_id)
    # Two returns on one line, both within its capacity (2 x 60,000 <= 138,000): only the one-live-return rule
    # can refuse the second.
    a = propose(c, s, "r4-a", "return_credit", "88-4916-1", "ACCT-4471", 60_000)
    b = propose(c, s, "r4-b", "return_credit", "88-4916-1", "ACCT-4471", 60_000)
    assert a.state == b.state == "Waiting"
    decisions = await race_two_approvals(harness, c, s, a, b)
    outcomes = sorted((d.outcome, d.action.reason) for d in decisions)
    assert outcomes == [("approved", None), ("refused", "return_already_reserved")]
    await c.start_demo(s)
    await until(lambda: approved_left(c, s) == 0, what="the approved return to settle")
    harness.check(c, s, drained=True)


@pytest.mark.killtest(case="R5", title="Credit over refundable capacity, refused at approval", expected="refused")
async def test_r5_over_capacity(harness: Harness) -> None:
    c = harness.coordinator()
    s, _ = await c.create_sandbox("visitor")
    await c.wait_closure(s.sandbox_id)
    # Each credit fits the line alone (138,000); together they don't (160,000).
    a = propose(c, s, "r5-a", "credit", "88-4916-1", "ACCT-4471", 100_000)
    b = propose(c, s, "r5-b", "credit", "88-4916-1", "ACCT-4471", 60_000)
    assert a.state == b.state == "Waiting"
    decisions = await race_two_approvals(harness, c, s, a, b)
    outcomes = sorted((d.outcome, d.action.reason) for d in decisions)
    assert outcomes == [("approved", None), ("refused", "exceeds_refundable_amount")]
    await c.start_demo(s)
    await until(lambda: approved_left(c, s) == 0, what="the approved credit to settle")
    harness.check(c, s, drained=True)


@pytest.mark.killtest(case="R6", title="A pre-existing conflict settles as DomainConflict", expected="settled")
async def test_r6_seeded_conflict(harness: Harness) -> None:
    c = harness.coordinator()
    s = await ready_demo(harness, c)
    with c.open_ledger(s.sandbox_id, 1) as led:
        conflict = led.conn.execute(
            "SELECT r.action_id, r.reason FROM receipt r WHERE r.settlement_status = 'rejected_domain_conflict'"
        ).fetchall()
        entries = led.conn.execute(
            "SELECT COUNT(*) FROM ledger_entry WHERE action_id IN (SELECT action_id FROM receipt"
            " WHERE settlement_status = 'rejected_domain_conflict')"
        ).fetchone()[0]
    harness.receipt.observe("conflicts", rows=[dict(r) for r in conflict], entries=entries)
    assert [(r[0], r[1]) for r in conflict] == [("A-1039", "line_already_returned")] and entries == 0
    harness.check(c, s, drained=True)


@pytest.mark.killtest(
    case="R7", title="Worker killed, visitor gone past expiry, closed and drained", expected="settled"
)
async def test_r7_abandoned_past_expiry(harness: Harness) -> None:
    c = harness.coordinator()
    s = await ready_demo(harness, c)
    await kill(harness, c, s)
    action = harness.approve(c, s)
    done = await c.tick(now=_plus(s.visitor_deadline, 1))
    harness.receipt.observe("tick", **done)
    await c.wait_closure(s.sandbox_id)
    after = c.sandbox(s.sandbox_id)
    assert after is not None and after.status == "inactive"
    with Ledger.open(c.ledger_path(s.sandbox_id, 1)) as led:
        assert led.action(action).state == "Applied"  # type: ignore[union-attr]
        assert led.meta().closure_reason == "expiry"
    harness.check(c, s, 1, drained=True)


# ---- N: negative controls (must fail or be incomplete) ---------------------------------------------------------------


@pytest.mark.killtest(case="N1", title="Kill with no running process", expected="incomplete")
async def test_n1_no_live_process(harness: Harness) -> None:
    c = harness.coordinator()
    s = await ready_demo(harness, c)
    await kill(harness, c, s)
    with pytest.raises(NoLiveWorker):
        await c.kill(s)
    harness.receipt.observe("second_kill_refused", error="NoLiveWorker")


@pytest.mark.killtest(case="N2", title="Exit not observed", expected="incomplete")
async def test_n2_exit_not_observed(harness: Harness) -> None:
    c = harness.coordinator(exit_timeout_ms=300)
    s = await ready_demo(harness, c)
    child = sup(c).live(s.sandbox_id, 1, "demo")
    assert child is not None
    loop = asyncio.get_running_loop()
    loop.remove_reader(child.pidfd)  # the supervisor stops watching: the exit happens but isn't observed
    with pytest.raises(ExitNotObserved):
        await c.kill(s)
    held = sup(c).slots.used["demo"]
    harness.receipt.observe("kill_reported_incomplete", slot_still_held=held == 1, child_registered=True)
    assert held == 1 and sup(c).registry  # nothing is released before the reap
    loop.add_reader(child.pidfd, sup(c)._on_readable, child)  # watching again: the exit is reaped now
    await until(child.exited.done, what="the exit to be observed")
    assert sup(c).slots.used["demo"] == 0 and child.exited.result().signal == signal.SIGKILL


@pytest.mark.killtest(case="N3", title="pidfd unavailable: refused, no PID fallback", expected="refused")
async def test_n3_pidfd_unavailable(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    c = harness.coordinator()
    s, _ = await c.create_sandbox("visitor")
    await c.wait_closure(s.sandbox_id)
    monkeypatch.delattr(os, "pidfd_open")
    with pytest.raises(PidfdUnavailable):
        await c.start_demo(s)
    harness.receipt.observe("start_refused", error="PidfdUnavailable", children=len(sup(c).registry))
    assert sup(c).registry == {}


@pytest.mark.killtest(case="N4", title="Lease expired mid-demo", expected="incomplete")
async def test_n4_lease_expired(harness: Harness) -> None:
    c = harness.coordinator()
    s = await ready_demo(harness, c)
    lease = c.lease(s.sandbox_id)
    assert lease is not None
    with pytest.raises(LeaseRefused, match="lease_expired"):
        await c.kill(s, now=_plus(lease.deadline, 1))
    harness.receipt.observe("kill_refused", reason="lease_expired")


# ---- lifecycle and fairness ------------------------------------------------------------------------------


def zombies() -> list[int]:
    me, found = os.getpid(), []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                stat = (d / "stat").read_text()
            except OSError:
                continue
            fields = stat[stat.rindex(")") + 2 :].split()
            if int(fields[1]) == me and fields[0] == "Z":
                found.append(int(d.name))
    return found


@pytest.mark.killtest(case="L1", title="Children and descriptors across kills and restarts", expected="settled")
async def test_l1_no_leaks_across_cycles(harness: Harness) -> None:
    c = harness.coordinator()
    s = await ready_demo(harness, c)
    await kill(harness, c, s)
    baseline = len(procinfo.open_fds())
    for _ in range(15):
        await restart_with(harness, c, s, None)
        await kill(harness, c, s)
    after = len(procinfo.open_fds())
    harness.receipt.observe(
        "descriptors", baseline=baseline, after=after, zombies=zombies(), slots=dict(sup(c).slots.used)
    )
    assert after == baseline and zombies() == [] and sup(c).slots.used == {"demo": 0, "drain": 0}


@pytest.mark.killtest(case="L2", title="Workers inherit no SQLite descriptors", expected="settled")
async def test_l2_no_inherited_descriptors(harness: Harness) -> None:
    report = harness.state / "fds"
    harness.env = lambda: {**Harness.env(harness), "KILLTEST_FD_REPORT": str(report)}  # type: ignore[method-assign]
    c = harness.coordinator()
    s, _ = await c.create_sandbox("visitor")
    await c.wait_closure(s.sandbox_id)
    with c.open_ledger(s.sandbox_id, 1) as held:  # the parent holds SQLite descriptors while it spawns
        held.approved_count()
        parent = procinfo.open_fds()
        await c.start_demo(s)
        await until(report.exists)
    fds = [int(x) for x in report.read_text().split()]
    harness.receipt.observe("worker_descriptors_before_handshake", fds=fds, parent_descriptors=len(parent))
    assert {0, 1, 2} <= set(fds) and len(fds) <= 4  # the three standard streams and the listing's own descriptor
    assert len(parent) > 4


@pytest.mark.killtest(case="L3", title="Recovery slots stay available while demo slots are full", expected="settled")
async def test_l3_recovery_while_demo_full(harness: Harness) -> None:
    c = harness.coordinator(demo_slots=1, recovery_slots=1)
    a = await ready_demo(harness, c, "visitor-a")
    b, _ = await c.create_sandbox("visitor-b")
    harness.approve(c, b)
    lease, worker = await c.start_demo(b)  # the only demo slot is taken: the lease queues
    assert lease.state == "queued" and worker is None
    await c.request_closure(b.sandbox_id, "reset")
    await c.wait_closure(b.sandbox_id)
    harness.receipt.observe("drained_with_demo_full", demo_slots_used=sup(c).slots.used["demo"])
    harness.check(c, b, 1, drained=True)
    assert sup(c).live(a.sandbox_id, 1, "demo") is not None


@pytest.mark.killtest(case="L4", title="One wedged sandbox while another completes", expected="settled")
async def test_l4_wedged_sandbox(harness: Harness) -> None:
    c = harness.coordinator()
    bad, _ = await c.create_sandbox("bad")
    good, _ = await c.create_sandbox("good")
    await asyncio.gather(c.wait_closure(bad.sandbox_id), c.wait_closure(good.sandbox_id))
    harness.fail_file.write_text(f"{bad.sandbox_id}_\n")
    harness.approve(c, bad)
    harness.approve(c, good)
    await c.request_closure(bad.sandbox_id, "reset")
    await c.request_closure(good.sandbox_id, "reset")
    await asyncio.gather(c.wait_closure(bad.sandbox_id), c.wait_closure(good.sandbox_id))
    bad_now, good_now = c.sandbox(bad.sandbox_id), c.sandbox(good.sandbox_id)
    assert bad_now is not None and good_now is not None
    harness.receipt.observe("statuses", bad=bad_now.status, good=good_now.status, breaker=c.breaker(bad.sandbox_id))
    assert c.sandbox(bad.sandbox_id).status == "breaker_open"  # type: ignore[union-attr]
    assert c.sandbox(good.sandbox_id).active_generation == 2  # type: ignore[union-attr]
    harness.check(c, good, 1, drained=True)
    harness.fail_file.unlink()
    await c.retry_breaker(bad.sandbox_id)
    await c.wait_closure(bad.sandbox_id)
    harness.check(c, bad, 1, drained=True)


@pytest.mark.killtest(case="L5", title="Long reader, then a completed post-drain TRUNCATE", expected="settled")
async def test_l5_long_reader(harness: Harness) -> None:
    c = harness.coordinator()
    s, _ = await c.create_sandbox("visitor")
    harness.approve(c, s)
    reader = Ledger.open(c.ledger_path(s.sandbox_id, 1))
    reader.conn.execute("BEGIN")
    reader.conn.execute("SELECT COUNT(*) FROM action").fetchone()
    await c.request_closure(s.sandbox_id, "reset")
    await until(lambda: any(a["kind"] == "checkpoint_busy" for a in c.alarms), what="a busy checkpoint")
    harness.receipt.observe("checkpoint_busy_reported")
    reader.conn.execute("COMMIT")
    reader.close()
    await c.wait_closure(s.sandbox_id)
    wal = Path(str(c.ledger_path(s.sandbox_id, 1)) + "-wal")
    harness.receipt.observe("after_truncate", wal_bytes=wal.stat().st_size if wal.exists() else None)
    assert not wal.exists() or wal.stat().st_size == 0
    harness.check(c, s, 1, drained=True)
