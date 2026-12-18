"""Coordinator logic (closure order, lazy generations, breaker, leases, reconciliation) on any system.

Workers here are the in-process test double; real processes and pidfds are covered by tests/killtest on Linux.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from approval_gate.coordinator import AdmissionRefused, Coordinator, LeaseRefused, ProofRequired, _plus
from approval_gate.ledger import Ledger, utc_now
from approval_gate.supervisor import NoLiveWorker
from tests.fakes import InProcessSupervisor


async def crash(c: Coordinator) -> None:
    """Stop a coordinator the way a crash would: cancel its tasks and drop its connection, settling nothing."""
    tasks = [*c.closures.values(), *c.recoveries.values()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    c.close()


def make(tmp_path: Path, sup: InProcessSupervisor | None = None, **kw: int) -> Coordinator:
    c = Coordinator(tmp_path / "state", supervisor=sup or InProcessSupervisor(), **kw)  # type: ignore[arg-type]
    c.open()
    return c


@pytest.fixture
async def coord(tmp_path: Path) -> AsyncIterator[Coordinator]:
    c = make(tmp_path)
    yield c
    await c.stop()


def waiting_and_approved(c: Coordinator, sandbox_id: str, g: int) -> tuple[str, str]:
    """Approve one Waiting action; return (still waiting id, approved id)."""
    with c.open_ledger(sandbox_id, g) as led:
        waiting = led.actions(state="Waiting")
        a = waiting[0]
        d = led.approve(a.action_id, generation=g, payload_digest=a.payload_digest, now=utc_now())
        assert d.outcome == "approved"
        return waiting[1].action_id, a.action_id


async def test_sandbox_creation_is_once_per_session(coord: Coordinator) -> None:
    s, created = await coord.create_sandbox("hash-a")
    again, created_again = await coord.create_sandbox("hash-a")
    assert created and not created_again and again.sandbox_id == s.sandbox_id
    row = coord.generation(s.sandbox_id, 1)
    assert row is not None and row.file_state == "ready"
    assert coord.ledger_path(s.sandbox_id, 1).exists()


async def test_reset_runs_the_five_steps_and_creates_the_next_file_lazily(coord: Coordinator) -> None:
    s, _ = await coord.create_sandbox("h")
    waiting_id, approved_id = waiting_and_approved(coord, s.sandbox_id, 1)
    await coord.request_closure(s.sandbox_id, "reset")
    assert coord.sandbox(s.sandbox_id).status == "closing"  # type: ignore[union-attr]
    await coord.wait_closure(s.sandbox_id)
    with coord.open_ledger(s.sandbox_id, 1) as led:
        assert led.meta().admission_closed
        assert led.action(waiting_id).state == "Expired"  # type: ignore[union-attr]
        assert led.action(approved_id).state == "Applied"  # type: ignore[union-attr]
        assert led.invariants(drained=True, acknowledged=[approved_id]) == []
    row = coord.generation(s.sandbox_id, 1)
    assert row is not None and row.file_state == "drained" and row.checkpointed_at is not None
    wal = Path(str(coord.ledger_path(s.sandbox_id, 1)) + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0  # truncated (SQLite removes it when the last reader closes)
    after = coord.sandbox(s.sandbox_id)
    assert after is not None and after.active_generation == 2 and after.status == "open"
    assert coord.generation(s.sandbox_id, 2) is None and not coord.ledger_path(s.sandbox_id, 2).exists()
    assert await coord.admit_mutation(after) == 2
    assert coord.ledger_path(s.sandbox_id, 2).exists()


async def test_closure_refuses_new_work_while_closing(tmp_path: Path) -> None:
    sup = InProcessSupervisor()
    sup.failing.add("never")
    c = make(tmp_path, sup)
    s, _ = await c.create_sandbox("h")
    await c.request_closure(s.sandbox_id, "reset")
    closing = c.sandbox(s.sandbox_id)
    assert closing is not None and closing.status == "closing"
    with pytest.raises(AdmissionRefused, match="closing"):
        c.check_admission(closing)
    await c.wait_closure(s.sandbox_id)
    await c.stop()


async def test_expiry_on_tick_drains_and_retires(coord: Coordinator) -> None:
    s, _ = await coord.create_sandbox("h")
    _, approved_id = waiting_and_approved(coord, s.sandbox_id, 1)
    done = await coord.tick(now=_plus(s.visitor_deadline, 1))
    assert done["expired_sandboxes"] == 1
    await coord.wait_closure(s.sandbox_id)
    assert coord.sandbox(s.sandbox_id).status == "inactive"  # type: ignore[union-attr]
    with coord.open_ledger(s.sandbox_id, 1) as led:
        assert led.invariants(drained=True, acknowledged=[approved_id]) == []


async def test_breaker_opens_for_one_sandbox_keeps_its_work_and_spares_others(tmp_path: Path) -> None:
    sup = InProcessSupervisor()
    c = make(tmp_path, sup, drain_backoff_ms=1)
    bad, _ = await c.create_sandbox("bad")
    good, _ = await c.create_sandbox("good")
    await c.wait_closure(bad.sandbox_id)  # the seed's recovery drain has settled before the drains start failing
    await c.wait_closure(good.sandbox_id)
    sup.failing.add(bad.sandbox_id)
    _, bad_approved = waiting_and_approved(c, bad.sandbox_id, 1)
    _, good_approved = waiting_and_approved(c, good.sandbox_id, 1)
    assert good_approved
    await c.request_closure(bad.sandbox_id, "reset")
    await c.request_closure(good.sandbox_id, "reset")
    await asyncio.gather(c.wait_closure(bad.sandbox_id), c.wait_closure(good.sandbox_id))
    assert c.sandbox(bad.sandbox_id).status == "breaker_open"  # type: ignore[union-attr]
    assert c.breaker(bad.sandbox_id)["failures"] == c.breaker_failures
    assert any(a["kind"] == "breaker_open" for a in c.alarms)
    with c.open_ledger(bad.sandbox_id, 1) as led:
        assert led.action(bad_approved).state == "Approved"  # type: ignore[union-attr]  # kept, not conflicted
        # Only the seed's own conflict, settled by the recovery drain at creation, before the drains began failing.
        assert led.totals()["receipts"]["rejected_domain_conflict"] == 1
    good_after = c.sandbox(good.sandbox_id)
    assert good_after is not None and good_after.status == "open" and good_after.active_generation == 2
    with pytest.raises(AdmissionRefused, match="breaker_open"):
        c.check_admission(c.sandbox(bad.sandbox_id))  # type: ignore[arg-type]
    sup.failing.clear()
    await c.retry_breaker(bad.sandbox_id)
    await c.wait_closure(bad.sandbox_id)
    with c.open_ledger(bad.sandbox_id, 1) as led:
        assert led.invariants(drained=True, acknowledged=[bad_approved]) == []
    assert c.sandbox(bad.sandbox_id).active_generation == 2  # type: ignore[union-attr]
    await c.stop()


async def test_demo_lease_kill_restart_and_refusals(coord: Coordinator) -> None:
    s, _ = await coord.create_sandbox("h")
    with pytest.raises(LeaseRefused, match="no_active_lease"):
        await coord.kill(s)
    lease, _child = await coord.start_demo(s)
    exit_ = await coord.kill(s)
    assert exit_.signal == 9
    with pytest.raises(NoLiveWorker):
        await coord.kill(s)  # N1: nothing left to kill
    await coord.restart(s)
    with pytest.raises(LeaseRefused, match="worker_already_running"):
        await coord.restart(s)
    with pytest.raises(LeaseRefused, match="lease_expired"):  # N4
        await coord.kill(s, now=_plus(lease.deadline, 1))


async def test_held_approval_settles_on_restart(coord: Coordinator) -> None:
    s, _ = await coord.create_sandbox("h")
    await coord.start_demo(s)
    await coord.kill(s)
    _, approved_id = waiting_and_approved(coord, s.sandbox_id, 1)
    with coord.open_ledger(s.sandbox_id, 1) as led:
        assert led.action(approved_id).state == "Approved"  # type: ignore[union-attr]
    await coord.restart(s)
    with coord.open_ledger(s.sandbox_id, 1) as led:
        assert led.action(approved_id).state == "Applied"  # type: ignore[union-attr]
        assert led.invariants(acknowledged=[approved_id]) == []


# ---- restart reconciliation ---------------------------------------------------------------------------------------


async def test_reconcile_resumes_an_interrupted_closure(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    _, approved_id = waiting_and_approved(c, s.sandbox_id, 1)
    # Interrupted right after the closure intent was recorded: nothing else happened.
    with c._write() as w:
        w.execute("UPDATE generation SET closure_id = 'cl-x', closure_reason = 'reset', closure_requested_at = 'x'")
        w.execute("UPDATE sandbox SET status = 'closing'")
    await crash(c)
    again = make(tmp_path)
    assert await again.reconcile() == []
    await again.wait_closure(s.sandbox_id)
    assert again.sandbox(s.sandbox_id).active_generation == 2  # type: ignore[union-attr]
    with again.open_ledger(s.sandbox_id, 1) as led:
        assert led.meta().closure_id == "cl-x"
        assert led.invariants(drained=True, acknowledged=[approved_id]) == []
    await again.stop()


async def test_reconcile_after_closure_commit_but_before_drain(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    _, approved_id = waiting_and_approved(c, s.sandbox_id, 1)
    with c.open_ledger(s.sandbox_id, 1) as led:
        led.close_admission(closure_id="cl-y", reason="reset", now=utc_now())
    with c._write() as w:
        w.execute("UPDATE generation SET closure_id = 'cl-y', closure_reason = 'reset', closure_requested_at = 'x'")
        w.execute("UPDATE generation SET file_state = 'closed', closed_at = 'x'")
        w.execute("UPDATE sandbox SET status = 'closing'")
    await crash(c)
    again = make(tmp_path)
    await again.reconcile()
    await again.wait_closure(s.sandbox_id)
    with again.open_ledger(s.sandbox_id, 1) as led:
        assert led.invariants(drained=True, acknowledged=[approved_id]) == []
    assert again.generation(s.sandbox_id, 1).file_state == "drained"  # type: ignore[union-attr]
    await again.stop()


async def test_reconcile_settles_accepted_work_in_an_open_generation(tmp_path: Path) -> None:  # K5 logic
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    _, approved_id = waiting_and_approved(c, s.sandbox_id, 1)
    await crash(c)
    again = make(tmp_path)
    await again.reconcile()
    await again.wait_closure(s.sandbox_id)
    with again.open_ledger(s.sandbox_id, 1) as led:
        assert led.action(approved_id).state == "Applied"  # type: ignore[union-attr]
        assert led.meta().generation == 1 and not led.meta().admission_closed
    await again.stop()


async def test_reconcile_quarantines_an_inconsistent_pointer(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    with c._write() as w:
        w.execute("DROP TRIGGER sandbox_pointer_advances_after_drain")
        w.execute("UPDATE sandbox SET active_generation = 2")
    await crash(c)
    again = make(tmp_path)
    problems = await again.reconcile()
    assert problems and "not drained" in problems[0]
    assert again.sandbox(s.sandbox_id).status == "quarantined"  # type: ignore[union-attr]
    assert any(a["kind"] == "reconcile_inconsistent" for a in again.alarms)
    await again.tick()
    assert again.sandbox(s.sandbox_id).status == "quarantined"  # type: ignore[union-attr]  # a tick never clears it
    await again.stop()


async def test_reconcile_quarantines_a_missing_file(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    await crash(c)
    for suffix in ("", "-wal", "-shm"):
        Path(str(c.ledger_path(s.sandbox_id, 1)) + suffix).unlink(missing_ok=True)
    again = make(tmp_path)
    problems = await again.reconcile()
    assert problems and "missing" in problems[0]
    assert not again.ledger_path(s.sandbox_id, 1).exists()  # never recreated as fresh state
    await again.stop()


async def test_reconcile_finishes_an_interrupted_creation(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    with c._write() as w:
        w.execute("INSERT INTO sandbox VALUES ('sbx-half', 'h2', 1, 'open', ?, 'x')", (s.visitor_deadline,))
        w.execute(
            "INSERT INTO generation (sandbox_id, generation, file_state, created_at)"
            " VALUES ('sbx-half', 1, 'creating', 'x')"
        )
        w.execute("INSERT INTO breaker (sandbox_id) VALUES ('sbx-half')")
    await crash(c)
    again = make(tmp_path)
    await again.reconcile()
    assert again.generation("sbx-half", 1).file_state == "ready"  # type: ignore[union-attr]
    with Ledger.open(again.ledger_path("sbx-half", 1)) as led:
        assert led.meta().sandbox_id == "sbx-half"
    await again.stop()


async def test_a_missing_file_stays_quarantined_through_ticks(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    await c.wait_closure(s.sandbox_id)
    await crash(c)
    for suffix in ("", "-wal", "-shm"):
        Path(str(c.ledger_path(s.sandbox_id, 1)) + suffix).unlink(missing_ok=True)
    again = make(tmp_path)
    await again.reconcile()
    for _ in range(3):
        await again.tick()
    current = again.sandbox(s.sandbox_id)
    assert current is not None and current.status == "quarantined"
    with pytest.raises(AdmissionRefused, match="quarantined"):
        await again.admit_mutation(current)
    assert not again.ledger_path(s.sandbox_id, 1).exists() and again.generation(s.sandbox_id, 2) is None
    await again.stop()


async def test_one_unreadable_sandbox_is_quarantined_and_the_others_reconcile(tmp_path: Path) -> None:
    c = make(tmp_path)
    bad, _ = await c.create_sandbox("bad")
    good, _ = await c.create_sandbox("good")
    await c.wait_closure(bad.sandbox_id)
    await c.wait_closure(good.sandbox_id)
    _, approved = waiting_and_approved(c, good.sandbox_id, 1)
    await crash(c)
    for suffix in ("-wal", "-shm"):
        Path(str(c.ledger_path(bad.sandbox_id, 1)) + suffix).unlink(missing_ok=True)
    c.ledger_path(bad.sandbox_id, 1).write_bytes(b"not a database" * 100)
    again = make(tmp_path)
    problems = await again.reconcile()
    assert len(problems) == 1 and bad.sandbox_id in problems[0]
    await again.wait_closure(good.sandbox_id)
    assert again.sandbox(bad.sandbox_id).status == "quarantined"  # type: ignore[union-attr]
    with again.open_ledger(good.sandbox_id, 1) as led:
        assert led.action(approved).state == "Applied"  # type: ignore[union-attr]
    await again.stop()


async def test_a_file_that_disagrees_with_its_record_is_quarantined(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    await c.wait_closure(s.sandbox_id)
    with c.open_ledger(s.sandbox_id, 1) as led:
        led.close_admission(closure_id="cl-x", reason="reset", now=utc_now())  # closed with no recorded intent
    await crash(c)
    again = make(tmp_path)
    problems = await again.reconcile()
    assert problems and "no recorded closure intent" in problems[0]
    await again.stop()


async def test_a_half_open_breaker_keeps_admission_closed_until_the_drain_succeeds(tmp_path: Path) -> None:
    sup = InProcessSupervisor()
    c = make(tmp_path, sup, drain_backoff_ms=1)
    s, _ = await c.create_sandbox("h")
    await c.wait_closure(s.sandbox_id)
    sup.failing.add(s.sandbox_id)
    _, approved = waiting_and_approved(c, s.sandbox_id, 1)
    c.wake(s)  # no lease: a recovery drain, which fails until the breaker opens
    await c.wait_closure(s.sandbox_id)
    assert c.sandbox(s.sandbox_id).status == "breaker_open"  # type: ignore[union-attr]
    await c.tick()  # half-open retry, still failing
    await c.wait_closure(s.sandbox_id)
    current = c.sandbox(s.sandbox_id)
    assert current is not None and current.status == "breaker_open"
    with pytest.raises(AdmissionRefused, match="breaker_open"):
        c.check_admission(current)
    sup.failing.clear()
    await c.tick()
    await c.wait_closure(s.sandbox_id)
    assert c.sandbox(s.sandbox_id).status == "open"  # type: ignore[union-attr]
    with c.open_ledger(s.sandbox_id, 1) as led:
        assert led.action(approved).state == "Applied"  # type: ignore[union-attr]
    await c.stop()


async def test_a_closure_requested_while_a_recovery_runs_still_closes(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")  # starts a recovery drain for the seed's approvals
    await c.request_closure(s.sandbox_id, "reset")
    await c.wait_closure(s.sandbox_id)
    after = c.sandbox(s.sandbox_id)
    assert after is not None and after.active_generation == 2 and after.status == "open"
    with c.open_ledger(s.sandbox_id, 1) as led:
        assert led.meta().admission_closed and led.invariants(drained=True) == []
    await c.stop()


async def test_an_interrupted_creation_with_approvals_is_finished_and_drained(tmp_path: Path) -> None:
    from approval_gate.seed import CLIENT_A

    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    await c.wait_closure(s.sandbox_id)
    with c._write() as w:
        w.execute("INSERT INTO sandbox VALUES ('sbx-half', 'h2', 1, 'open', ?, 'x')", (s.visitor_deadline,))
        w.execute(
            "INSERT INTO generation (sandbox_id, generation, file_state, created_at)"
            " VALUES ('sbx-half', 1, 'creating', 'x')"
        )
        w.execute("INSERT INTO breaker (sandbox_id) VALUES ('sbx-half')")
    await crash(c)
    again = make(tmp_path)
    assert await again.reconcile() == []
    await again.wait_closure("sbx-half")
    with again.open_ledger("sbx-half", 1) as led:
        assert led.approved_count() == 0 and led.totals()["receipts"]["applied"] > 0
    assert len(CLIENT_A.examples) > 0
    await again.stop()


async def test_expiry_of_a_generation_still_being_created_closes_and_drains_it(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")
    await c.wait_closure(s.sandbox_id)
    await c.request_closure(s.sandbox_id, "reset")
    await c.wait_closure(s.sandbox_id)
    with c._write() as w:
        w.execute(
            "INSERT INTO generation (sandbox_id, generation, file_state, created_at) VALUES (?, 2, 'creating', 'x')",
            (s.sandbox_id,),
        )
    await c.request_closure(s.sandbox_id, "expiry")
    await c.wait_closure(s.sandbox_id)
    assert c.sandbox(s.sandbox_id).status == "inactive"  # type: ignore[union-attr]
    with c.open_ledger(s.sandbox_id, 2) as led:
        assert led.meta().admission_closed and led.invariants(drained=True) == []
    await c.stop()


async def test_decisions_use_the_committed_state_not_a_stale_snapshot(coord: Coordinator) -> None:
    s, _ = await coord.create_sandbox("h")
    await coord.start_demo(s)
    stale = s
    await coord.request_closure(s.sandbox_id, "reset")
    await coord.wait_closure(s.sandbox_id)
    with pytest.raises(LeaseRefused):
        await coord.kill(stale)  # the closure ended the lease; the old snapshot doesn't bring it back


async def test_a_demo_started_during_a_closure_is_withdrawn(tmp_path: Path) -> None:
    sup = InProcessSupervisor()
    c = make(tmp_path, sup)
    s, _ = await c.create_sandbox("h")
    await c.wait_closure(s.sandbox_id)
    real_spawn = sup.spawn

    async def spawn_then_close(*args: object) -> object:
        child = await real_spawn(*args)  # type: ignore[arg-type]
        with c._write() as w:
            w.execute("UPDATE sandbox SET status = 'closing' WHERE sandbox_id = ?", (s.sandbox_id,))
        return child

    sup.spawn = spawn_then_close  # type: ignore[method-assign,assignment]
    with pytest.raises(AdmissionRefused, match="closing"):
        await c.start_demo(s)
    assert sup.live(s.sandbox_id, 1, "demo") is None and c.lease(s.sandbox_id) is None
    await c.stop()


async def test_approvals_outside_a_lease_settle_and_inside_a_killed_demo_they_hold(coord: Coordinator) -> None:
    s, _ = await coord.create_sandbox("h")
    _, outside = waiting_and_approved(coord, s.sandbox_id, 1)
    coord.wake(s)
    await coord.wait_closure(s.sandbox_id)
    with coord.open_ledger(s.sandbox_id, 1) as led:
        assert led.action(outside).state == "Applied"  # type: ignore[union-attr]
    await coord.start_demo(s)
    await coord.kill(s)
    _, inside = waiting_and_approved(coord, s.sandbox_id, 1)
    coord.wake(s)
    await coord.wait_closure(s.sandbox_id)
    with coord.open_ledger(s.sandbox_id, 1) as led:
        assert led.action(inside).state == "Approved"  # type: ignore[union-attr]  # held until the restart


async def test_a_demo_workers_operational_exit_counts_toward_the_breaker(coord: Coordinator) -> None:
    from approval_gate.supervisor import WorkerExit

    s, _ = await coord.create_sandbox("h")
    child: Any = type("C", (), {"kind": "demo", "sandbox_id": s.sandbox_id})()
    await coord.on_worker_exit(child, WorkerExit(1, "w", 1, 1, None, 75, "exited", utc_now()))
    assert coord.breaker(s.sandbox_id)["failures"] == 1


async def test_without_worker_control_a_closure_waits_and_counts_no_failure(tmp_path: Path) -> None:
    c = make(tmp_path, InProcessSupervisor(), workers_available=False)
    s, _ = await c.create_sandbox("h")
    _, approved_id = waiting_and_approved(c, s.sandbox_id, 1)
    await c.request_closure(s.sandbox_id, "reset")
    await c.wait_closure(s.sandbox_id)
    assert c.sandbox(s.sandbox_id).status == "closing"  # type: ignore[union-attr]
    assert c.breaker(s.sandbox_id)["failures"] == 0
    assert any(a["kind"] == "worker_control_unavailable" for a in c.alarms)
    with c.open_ledger(s.sandbox_id, 1) as led:
        assert led.action(approved_id).state == "Approved"  # type: ignore[union-attr]
        assert led.meta().admission_closed  # closure step 1 committed; the drain waits for a worker
    await c.stop()


async def test_a_closure_with_nothing_approved_needs_no_worker(tmp_path: Path) -> None:
    c = make(tmp_path)
    s, _ = await c.create_sandbox("h")  # the seed's approvals settle while workers can start
    c.workers_available = False
    await c.request_closure(s.sandbox_id, "reset")
    await c.wait_closure(s.sandbox_id)
    after = c.sandbox(s.sandbox_id)
    assert after is not None and after.status == "open" and after.active_generation == 2
    await c.stop()


async def test_a_queued_lease_whose_sandbox_began_closing_is_not_started(tmp_path: Path) -> None:
    sup = InProcessSupervisor(demo_slots=1)
    c = make(tmp_path, sup)
    sup.on_exit = c.on_worker_exit
    a, _ = await c.create_sandbox("a")
    b, _ = await c.create_sandbox("b")
    await asyncio.gather(c.wait_closure(a.sandbox_id), c.wait_closure(b.sandbox_id))
    await c.start_demo(a)
    lease, worker = await c.start_demo(b)
    assert lease.state == "queued" and worker is None
    real_spawn = sup.spawn

    async def spawn_then_close(*args: object) -> object:
        child = await real_spawn(*args)  # type: ignore[arg-type]
        with c._write() as w:
            w.execute("UPDATE sandbox SET status = 'closing' WHERE sandbox_id = ?", (b.sandbox_id,))
        return child

    sup.spawn = spawn_then_close  # type: ignore[method-assign,assignment]
    await c.request_closure(a.sandbox_id, "reset")  # ends a's lease: promotion starts b's worker, then sees
    await c.wait_closure(a.sandbox_id)  # b closing and withdraws it
    for _ in range(50):
        await asyncio.sleep(0)
    assert sup.live(b.sandbox_id, 1, "demo") is None
    assert c.lease(b.sandbox_id).state == "ended"  # type: ignore[union-attr]  # b no longer admits work
    await c.stop()


async def test_one_broken_queued_sandbox_does_not_block_the_next(tmp_path: Path) -> None:
    from approval_gate import db

    sup = InProcessSupervisor(demo_slots=1)
    c = make(tmp_path, sup)
    sup.on_exit = c.on_worker_exit
    a, _ = await c.create_sandbox("a")
    b, _ = await c.create_sandbox("b")
    d, _ = await c.create_sandbox("d")
    for s in (a, b, d):
        await c.wait_closure(s.sandbox_id)
    await c.start_demo(a)
    await c.start_demo(b)
    await c.start_demo(d)
    real_spawn = sup.spawn

    async def broken_for_b(sandbox_id: str, *args: object) -> object:
        if sandbox_id == b.sandbox_id:
            raise db.StorageError("unreadable")
        return await real_spawn(sandbox_id, *args)  # type: ignore[arg-type]

    sup.spawn = broken_for_b  # type: ignore[method-assign,assignment]
    await c.request_closure(a.sandbox_id, "reset")  # ends a's lease and frees its slot
    await c.wait_closure(a.sandbox_id)
    for _ in range(50):
        await asyncio.sleep(0)
    assert sup.live(d.sandbox_id, 1, "demo") is not None
    assert any(x["kind"] == "promotion_failed" for x in c.alarms)
    await c.stop()


async def test_an_expired_lease_without_a_worker_gives_its_slot_to_the_queue(tmp_path: Path) -> None:
    sup = InProcessSupervisor(demo_slots=1)
    c = make(tmp_path, sup, lease_s=1)
    sup.on_exit = c.on_worker_exit
    a, _ = await c.create_sandbox("a")
    b, _ = await c.create_sandbox("b")
    await c.start_demo(a)
    assert (await c.start_demo(b))[0].state == "queued"
    await c.kill(a)  # a's lease still holds the slot
    assert c.lease(b.sandbox_id).state == "queued"  # type: ignore[union-attr]
    later = (datetime.now(UTC) + timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    await c.tick(now=later)  # a's lease expires with no worker to exit; the tick hands its slot on
    assert c.lease(b.sandbox_id).state == "active"  # type: ignore[union-attr]
    assert sup.live(b.sandbox_id, 1, "demo") is not None
    await c.stop()


@pytest.mark.parametrize("outcome", ["queued", "proof_required"])
async def test_a_new_lease_request_that_ends_an_expired_lease_settles_its_held_approvals(
    tmp_path: Path, outcome: str
) -> None:
    # The request reaches an expired lease before the tick does and ends it, but starts no worker of its own:
    # the approvals held during that lease's crash demo settle in a recovery slot, as the tick would settle them.
    sup = InProcessSupervisor(demo_slots=1)
    c = make(tmp_path, sup, lease_s=1)
    a, _ = await c.create_sandbox("a")
    b, _ = await c.create_sandbox("b")
    await asyncio.gather(c.wait_closure(a.sandbox_id), c.wait_closure(b.sandbox_id))
    await c.start_demo(a)
    await c.kill(a)
    _, held = waiting_and_approved(c, a.sandbox_id, 1)
    later = (datetime.now(UTC) + timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if outcome == "queued":
        assert (await c.start_demo(b))[0].state == "queued"  # b waits for a's slot
        lease, worker = await c.start_demo(a, now=later)  # a's next lease queues behind b
        assert lease.state == "queued" and worker is None
    else:
        with pytest.raises(ProofRequired):
            await c.start_demo(a, proof_watermark=0, prove=lambda: False, now=later)
    assert sup.live(a.sandbox_id, 1, "demo") is None
    await c.wait_closure(a.sandbox_id)
    with c.open_ledger(a.sandbox_id, 1) as led:
        assert led.action(held).state == "Applied"  # type: ignore[union-attr]
        assert led.invariants(acknowledged=[held]) == []
    await c.stop()


async def test_a_queued_lease_ends_when_its_sandbox_stops_admitting(tmp_path: Path) -> None:
    sup = InProcessSupervisor(demo_slots=1)
    c = make(tmp_path, sup)
    a, _ = await c.create_sandbox("a")
    b, _ = await c.create_sandbox("b")
    await c.start_demo(a, source=("addr-a", "net-a"))
    await c.start_demo(b, source=("addr-b", "net-b"))
    with c._write() as w:
        w.execute("UPDATE sandbox SET status = 'quarantined' WHERE sandbox_id = ?", (b.sandbox_id,))
    await c.tick()
    assert c.lease(b.sandbox_id).state == "ended"  # type: ignore[union-attr]
    assert c.lease_occupancy() == 100  # only a's lease is left
    await c.stop()


async def test_promotion_is_fair_across_prefixes_on_every_start(tmp_path: Path) -> None:
    sup = InProcessSupervisor(demo_slots=2)
    c = make(tmp_path, sup, lease_s=1)
    sup.on_exit = c.on_worker_exit
    boxes = {}
    for name in ("x", "y", "a1", "a2", "b1"):
        boxes[name], _ = await c.create_sandbox(name)
    await c.start_demo(boxes["x"], source=("addr-x", "net-x"))
    await c.start_demo(boxes["y"], source=("addr-y", "net-y"))
    for name, net in (("a1", "net-a"), ("a2", "net-a"), ("b1", "net-b")):  # queued in this order
        assert (await c.start_demo(boxes[name], source=(f"addr-{name}", net)))[0].state == "queued"
    later = (datetime.now(UTC) + timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    await c.tick(now=later)  # both slots free at once
    states = {n: c.lease(boxes[n].sandbox_id).state for n in ("a1", "a2", "b1")}  # type: ignore[union-attr]
    assert states == {"a1": "active", "a2": "queued", "b1": "active"}  # one each, not both to net-a
    await c.stop()


async def test_a_restart_that_loses_to_a_closure_leaves_no_worker(tmp_path: Path) -> None:
    sup = InProcessSupervisor()
    c = make(tmp_path, sup)
    s, _ = await c.create_sandbox("h")
    await c.start_demo(s)
    await c.kill(s)
    real_spawn = sup.spawn

    async def spawn_then_close(*args: object) -> object:
        child = await real_spawn(*args)  # type: ignore[arg-type]
        with c._write() as w:
            w.execute("UPDATE sandbox SET status = 'closing' WHERE sandbox_id = ?", (s.sandbox_id,))
        return child

    sup.spawn = spawn_then_close  # type: ignore[method-assign,assignment]
    with pytest.raises(AdmissionRefused, match="closing"):
        await c.restart(s)
    assert sup.live(s.sandbox_id, 1, "demo") is None
    await c.stop()


class HeldDrains(InProcessSupervisor):
    """Drain workers that keep running until the test releases them, like a real worker still settling."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def _drain(self, child: Any) -> None:
        await self.release.wait()
        await super()._drain(child)


async def test_stopping_during_a_drain_leaves_the_workers_exit_for_the_supervisor(tmp_path: Path) -> None:
    """Coordinator stop cancels the recovery task while it waits for its drain worker. That cancellation must not
    cancel the worker's exit future, which belongs to the supervisor: its shutdown still waits for that exit, and
    a cancelled future makes the shutdown raise CancelledError instead (seen in CI as a teardown error in R2)."""
    sup = HeldDrains()
    c = make(tmp_path, sup)
    sup.release.set()
    s, _ = await c.create_sandbox("h")  # the seed's approvals settle during creation
    sup.release.clear()  # from here on, drain workers run until released
    waiting_and_approved(c, s.sandbox_id, 1)
    c.wake(s)  # no lease: the approval settles in a recovery drain
    for _ in range(500):
        if sup.live(s.sandbox_id, 1, "drain") is not None:
            break
        await asyncio.sleep(0.01)
    drain = sup.live(s.sandbox_id, 1, "drain")
    assert drain is not None
    recovery = c.recoveries[s.sandbox_id]
    for _ in range(10):
        await asyncio.sleep(0)  # the recovery task is now waiting for the drain's exit
    recovery.cancel()
    await asyncio.gather(recovery, return_exceptions=True)
    assert not drain.exited.cancelled()
    sup.release.set()
    exit_ = await sup.wait_exit(drain)
    assert exit_.code == 0
    await c.stop()


async def test_two_drains_of_one_generation_never_spawn_past_an_open_breaker(tmp_path: Path) -> None:
    """Architecture section 4: after N consecutive failures the sandbox yields its retry slot.

    Forces the interleaving seen in review: a second drain loop of the same generation (a closure next to a
    recovery) passes its breaker check, then waits in its read of the Approved count while the first loop records
    the failure that opens the breaker. It must not spawn another worker after that.
    """
    sup = InProcessSupervisor()
    c = make(tmp_path, sup, drain_backoff_ms=1)
    s, _ = await c.create_sandbox("h")
    await c.wait_closure(s.sandbox_id)
    waiting_and_approved(c, s.sandbox_id, 1)
    sup.failing.add(s.sandbox_id)
    path = c.ledger_path(s.sandbox_id, 1)

    second = contextvars.ContextVar("second", default=False)
    breaker_opened = threading.Event()
    real_approved, real_record_failure = c._approved, c._record_failure

    def approved(p: Path) -> int:
        if second.get():  # the second loop reads its count only once the first has opened the breaker
            assert breaker_opened.wait(10), "the first drain never opened the breaker"
        return real_approved(p)

    def record_failure(sandbox_id: str, error: str) -> int:
        n = real_record_failure(sandbox_id, error)
        if n >= c.breaker_failures:
            breaker_opened.set()
        return n

    spawned_while_open: list[str] = []
    real_spawn = sup.spawn

    async def spawn(sandbox_id: str, g: int, kind: Any, ledger_path: Path) -> Any:
        if c._breaker_open(sandbox_id):
            spawned_while_open.append(kind)
        return await real_spawn(sandbox_id, g, kind, ledger_path)

    c._approved = approved  # type: ignore[method-assign,assignment]
    c._record_failure = record_failure  # type: ignore[method-assign]
    sup.spawn = spawn  # type: ignore[method-assign,assignment]

    async def second_drain() -> bool:
        second.set(True)
        return await c._drain(s.sandbox_id, 1, path)

    results = await asyncio.gather(c._drain(s.sandbox_id, 1, path), second_drain())
    assert list(results) == [False, False]
    assert spawned_while_open == []
    assert c.breaker(s.sandbox_id)["failures"] == c.breaker_failures
    assert len([x for x in sup.spawned if x.kind == "drain"]) == 1 + c.breaker_failures  # the seed's, then three
    await c.stop()


async def test_a_recovery_and_a_closure_together_stop_at_the_breaker(tmp_path: Path) -> None:
    """The public paths behind the race above: an approval outside a lease starts a recovery drain, and a reset
    started straight after it drains the same generation. No drain worker starts once the breaker is open, and the
    count stops at N. (The closure's own successful step in between may reset the count: failures are consecutive.)"""
    sup = InProcessSupervisor()
    c = make(tmp_path, sup, drain_backoff_ms=1)
    s, _ = await c.create_sandbox("h")
    await c.wait_closure(s.sandbox_id)
    spawned_while_open: list[str] = []
    real_spawn = sup.spawn

    async def spawn(sandbox_id: str, g: int, kind: Any, ledger_path: Path) -> Any:
        if c._breaker_open(sandbox_id):
            spawned_while_open.append(kind)
        return await real_spawn(sandbox_id, g, kind, ledger_path)

    sup.spawn = spawn  # type: ignore[method-assign,assignment]
    sup.failing.add(s.sandbox_id)
    waiting_and_approved(c, s.sandbox_id, 1)
    c.wake(s)  # no lease: settle in a recovery slot
    assert s.sandbox_id in c.recoveries and not c.recoveries[s.sandbox_id].done()
    await c.request_closure(s.sandbox_id, "reset")
    await c.wait_closure(s.sandbox_id)
    assert c.sandbox(s.sandbox_id).status == "breaker_open"  # type: ignore[union-attr]
    assert c.breaker(s.sandbox_id)["failures"] == c.breaker_failures
    assert spawned_while_open == []
    assert c._drains == {}  # the per-generation drain turn is released
    await c.stop()
