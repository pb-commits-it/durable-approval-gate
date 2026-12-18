import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from approval_gate import db
from approval_gate.ledger import (
    Action,
    Closure,
    ConflictingDecision,
    DeadlinePassed,
    DigestMismatch,
    GenerationClosed,
    Ledger,
    LedgerCorruption,
    NotFound,
    StaleGeneration,
    UnknownTarget,
)
from approval_gate.seed import CLIENT_A, Line
from tests.helpers import SMALL, T0, approve, new_ledger, proposal, start_worker, ts


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return new_ledger(tmp_path)


# ---- creation -------------------------------------------------------------------------------------------------


def test_creation_is_idempotent_for_the_same_identity(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    assert led.create(sandbox_id="sbx-test", generation=1, visitor_deadline="x", seed=SMALL, now=T0) is False
    with pytest.raises(LedgerCorruption):
        led.create(sandbox_id="other", generation=1, visitor_deadline="x", seed=SMALL, now=T0)


def test_interrupted_creation_leaves_nothing_and_a_retry_succeeds(tmp_path: Path) -> None:
    broken = replace(SMALL, lines=(*SMALL.lines, Line("L-X", "ACCT-MISSING", "S", "x", 1)))
    led = Ledger.open(tmp_path / "g.db", create=True)
    with pytest.raises(sqlite3.IntegrityError):
        led.create(sandbox_id="s", generation=1, visitor_deadline="x", seed=broken, now=T0)
    assert led.conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0
    assert led.create(sandbox_id="s", generation=1, visitor_deadline="2999", seed=SMALL, now=T0) is True


def test_client_a_seed_is_deterministic_and_loads_cleanly(tmp_path: Path) -> None:
    assert CLIENT_A.digest == replace(CLIENT_A).digest
    led = new_ledger(tmp_path, CLIENT_A)
    totals = led.totals()
    assert totals["states"]["Approved"] + totals["states"]["Waiting"] == len(CLIENT_A.examples)
    assert totals["ledger_entries"] == 0
    first = led.events(limit=1)[0]
    assert first["kind"] == "generation.created" and first["detail"]["seed_sha256"] == CLIENT_A.digest
    assert led.invariants() == []


# ---- proposals --------------------------------------------------------------------------------------------------


def test_proposal_retry_returns_the_original(led: Ledger) -> None:
    a, created = led.propose(proposal(1), now=T0)
    b, again = led.propose(proposal(1), now=ts(5))
    assert created and not again and a == b
    assert led.totals()["states"]["Waiting"] == 1


def test_same_request_id_with_another_payload_is_refused(led: Ledger) -> None:
    led.propose(proposal(1), now=T0)
    with pytest.raises(DigestMismatch):
        led.propose(replace(proposal(1), amount_cents=59_999), now=T0)


def test_unknown_targets_are_refused(led: Ledger) -> None:
    with pytest.raises(UnknownTarget):
        led.propose(proposal(1, line="L-404"), now=T0)
    with pytest.raises(UnknownTarget):
        led.propose(replace(proposal(2), operation="refund"), now=T0)


@pytest.mark.parametrize(("amount", "by_policy"), [(49_999, True), (50_000, False), (50_001, False), (1, True)])
def test_threshold_is_inclusive_at_500_dollars(led: Ledger, amount: int, by_policy: bool) -> None:
    a, _ = led.propose(proposal(1, amount=amount), now=T0)
    assert a.needs_person is (not by_policy)
    assert a.state == ("Approved" if by_policy else "Waiting")
    assert a.decided_by == ("policy" if by_policy else None)


def test_no_proposal_after_closure_or_deadline(tmp_path: Path) -> None:
    led = new_ledger(tmp_path, deadline=ts(1000))
    with pytest.raises(DeadlinePassed):
        led.propose(proposal(1), now=ts(1000))
    led.close_admission(closure_id="c", reason="expiry", now=ts(10))
    with pytest.raises(GenerationClosed):
        led.propose(proposal(2), now=ts(11))


# ---- approval and rejection -----------------------------------------------------------------------------------


def test_approval_reserves_and_repeats_return_the_recorded_decision(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    assert approve(led, a) == "approved"
    assert approve(led, a) == "repeat"  # R2: a double-click reserves once
    res = led.conn.execute("SELECT status FROM reservation WHERE action_id = ?", (a.action_id,)).fetchall()
    assert [r[0] for r in res] == ["live"]


def test_approval_checks_identity_digest_and_generation(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    with pytest.raises(DigestMismatch):
        led.approve(a.action_id, generation=1, payload_digest="0" * 64, now=T0)
    with pytest.raises(StaleGeneration):
        led.approve(a.action_id, generation=2, payload_digest=a.payload_digest, now=T0)
    with pytest.raises(NotFound):
        led.approve("A-9999", generation=1, payload_digest=a.payload_digest, now=T0)
    assert led.action(a.action_id).state == "Waiting"  # type: ignore[union-attr]


def test_approval_refuses_after_the_deadline(tmp_path: Path) -> None:
    led = new_ledger(tmp_path, deadline=ts(100))
    a, _ = led.propose(proposal(1), now=ts(1))
    with pytest.raises(DeadlinePassed):
        approve(led, a, now=ts(100))


def test_credit_over_refundable_capacity_is_refused_at_approval(led: Ledger) -> None:  # R5
    a, _ = led.propose(proposal(1, line="L-2", amount=60_000), now=T0)
    b, _ = led.propose(proposal(2, line="L-2", amount=50_000), now=T0)
    assert approve(led, a) == "approved"
    d = led.approve(b.action_id, generation=1, payload_digest=b.payload_digest, now=T0)
    assert d.outcome == "refused" and d.action.state == "Rejected"
    assert d.action.reason == "exceeds_refundable_amount"
    assert led.conn.execute("SELECT COUNT(*) FROM reservation WHERE action_id = ?", (b.action_id,)).fetchone()[0] == 0


def test_duplicate_return_reservation_is_refused(led: Ledger) -> None:  # R4
    r = dict(line="L-1", amount=50_000, op="return_credit")
    a, _ = led.propose(proposal(1, **r), now=T0)  # type: ignore[arg-type]
    b, _ = led.propose(proposal(2, **r), now=T0)  # type: ignore[arg-type]
    assert approve(led, a) == "approved"
    d = led.approve(b.action_id, generation=1, payload_digest=b.payload_digest, now=T0)
    assert d.action.reason == "return_already_reserved"


def test_return_on_a_returned_line_is_refused(led: Ledger) -> None:
    a, _ = led.propose(proposal(1, line="L-R", amount=60_000, op="return_credit", account="ACCT-2"), now=T0)
    d = led.approve(a.action_id, generation=1, payload_digest=a.payload_digest, now=T0)
    assert d.action.state == "Rejected" and d.action.reason == "line_already_returned"


def test_line_on_another_account_is_refused(led: Ledger) -> None:
    a, _ = led.propose(proposal(1, line="L-3", amount=10_000, account="ACCT-1"), now=T0)
    assert a.state == "Rejected" and a.reason == "line_not_on_account" and a.decided_by == "policy"


def test_rejection_and_conflicting_decisions(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    assert led.reject(a.action_id, generation=1, now=T0).outcome == "refused"
    assert led.reject(a.action_id, generation=1, now=T0).outcome == "repeat"
    with pytest.raises(ConflictingDecision):
        approve(led, a)  # the visitor's own rejection is on record: approving now is a conflicting decision
    b, _ = led.propose(proposal(2), now=T0)
    approve(led, b)
    with pytest.raises(ConflictingDecision):
        led.reject(b.action_id, generation=1, now=T0)


# ---- settlement ---------------------------------------------------------------------------------------------------


def test_settlement_applies_once_with_every_effect_together(led: Ledger) -> None:
    a, _ = led.propose(proposal(1, amount=60_000), now=T0)
    approve(led, a)
    w = start_worker(led)
    s = led.settle_next(worker_run_id=w, now=ts(1))
    assert s is not None and s.status == "applied" and s.entry_no == 1
    assert led.settle_next(worker_run_id=w, now=ts(2)) is None
    t = led.totals()
    assert t["ledger_entries"] == 1 and t["ledger_total_cents"] == 60_000
    assert t["balances"]["ACCT-1"] == 60_000 and t["receipts"]["applied"] == 1
    assert led.invariants(drained=True, acknowledged=[a.action_id]) == []


def test_preexisting_conflict_settles_as_domain_conflict_with_no_effect(led: Ledger) -> None:  # R6
    a, _ = led.propose(proposal(1, line="L-3", amount=30_000, op="return_credit", account="ACCT-2"), now=T0)
    approve(led, a)
    led.conn.execute("UPDATE order_line SET returned = 1 WHERE line_id = 'L-3'")  # returned outside the gate
    s = led.settle_next(worker_run_id=start_worker(led), now=ts(1))
    assert s is not None and s.status == "rejected_domain_conflict" and s.reason == "line_already_returned"
    t = led.totals()
    assert t["ledger_entries"] == 0 and t["balances"]["ACCT-2"] == 0
    assert led.action(a.action_id).state == "DomainConflict"  # type: ignore[union-attr]
    assert led.invariants(drained=True, acknowledged=[a.action_id]) == []


def test_an_exception_before_commit_writes_nothing(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    approve(led, a)
    w = start_worker(led)

    class Boom:
        def before_begin(self) -> None:
            pass

        def before_commit(self, action_id: str) -> None:
            raise RuntimeError("stopped at apply.before_commit")

        def after_commit(self, action_id: str) -> None:
            raise AssertionError("not reached")

    with pytest.raises(RuntimeError):
        led.settle_next(worker_run_id=w, now=ts(1), hooks=Boom())
    assert led.action(a.action_id).state == "Approved"  # type: ignore[union-attr]
    assert led.totals()["receipts"] == {"applied": 0, "rejected_domain_conflict": 0}
    assert led.invariants(acknowledged=[a.action_id]) == []
    assert led.settle_next(worker_run_id=w, now=ts(2)) is not None


def test_an_approval_landing_after_the_hook_check_is_not_settled_past_before_begin(tmp_path: Path) -> None:
    """The kill-test pause point apply.before_begin must hold every settlement, including one whose approval
    commits between the worker's check for Approved work and its write transaction (a slow worker start)."""
    led = new_ledger(tmp_path)
    a, _ = led.propose(proposal(1), now=T0)
    w = start_worker(led)
    worker = Ledger.open(tmp_path / "sbx_1.db")
    real_count = worker.approved_count

    def count_then_someone_approves() -> int:
        n = real_count()
        if n == 0 and led.action(a.action_id).state == "Waiting":  # type: ignore[union-attr]
            assert approve(led, a) == "approved"  # another connection commits right after the check
        return n

    worker.approved_count = count_then_someone_approves  # type: ignore[method-assign]
    calls: list[str] = []

    class Hold:
        def before_begin(self) -> None:
            calls.append("before_begin")

        def before_commit(self, action_id: str) -> None:
            calls.append("before_commit")

        def after_commit(self, action_id: str) -> None:
            calls.append("after_commit")

    assert worker.settle_next(worker_run_id=w, now=ts(1), hooks=Hold()) is None
    assert calls == [] and led.action(a.action_id).state == "Approved"  # type: ignore[union-attr]
    s = worker.settle_next(worker_run_id=w, now=ts(2), hooks=Hold())  # the next pass (the wake) holds it
    assert s is not None and calls == ["before_begin", "before_commit", "after_commit"]
    # Without hooks (the production worker) the same interleaving settles in that same pass, as before.
    b, _ = led.propose(proposal(2, line="L-2"), now=T0)
    worker.approved_count = real_count  # type: ignore[method-assign]
    assert approve(led, b) == "approved"
    assert worker.settle_next(worker_run_id=w, now=ts(3)) is not None


def test_a_lock_timeout_during_settlement_is_operational_not_a_conflict(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    a, _ = led.propose(proposal(1), now=T0)
    approve(led, a)
    w = start_worker(led)
    other = db.connect(tmp_path / "sbx_1.db", busy_timeout_ms=2000)
    hurried = Ledger.open(tmp_path / "sbx_1.db", busy_timeout_ms=50)
    with db.write(other, 2000), pytest.raises(db.LockTimeout):
        hurried.settle_next(worker_run_id=w, now=ts(1))
    assert led.action(a.action_id).state == "Approved"  # type: ignore[union-attr]
    assert led.totals()["receipts"]["rejected_domain_conflict"] == 0


def test_an_exited_worker_cannot_settle(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    approve(led, a)
    w = start_worker(led)
    led.record_worker_exit(w, exit_signal=9, exit_code=None, now=ts(1), why="test")
    with pytest.raises(LedgerCorruption):
        led.settle_next(worker_run_id=w, now=ts(2))


# ---- closure, races and checkpoints -------------------------------------------------------------------------------


def test_closure_expires_waiting_keeps_approved_and_is_idempotent(led: Ledger) -> None:
    w_, _ = led.propose(proposal(1), now=T0)
    ap, _ = led.propose(proposal(2), now=T0)
    approve(led, ap)
    c = led.close_admission(closure_id="c-1", reason="reset", now=ts(1))
    assert c.expired == (w_.action_id,) and not c.already_closed
    again = led.close_admission(closure_id="c-2", reason="expiry", now=ts(2))
    assert again.already_closed and again.closure_id == "c-1"
    assert led.action(ap.action_id).state == "Approved"  # type: ignore[union-attr]
    assert led.invariants(acknowledged=[ap.action_id]) == []
    led.settle_next(worker_run_id=start_worker(led), now=ts(3))
    assert led.invariants(drained=True, acknowledged=[ap.action_id]) == []


def test_closure_first_means_the_approval_is_refused(led: Ledger) -> None:  # R3, one order
    a, _ = led.propose(proposal(1), now=T0)
    led.close_admission(closure_id="c", reason="reset", now=ts(1))
    with pytest.raises(GenerationClosed):
        approve(led, a, now=ts(2))


def test_approval_against_closure_race_never_acknowledges_lost_work(
    tmp_path: Path,
) -> None:  # R3, both orders
    seen: set[str] = set()
    for i in range(30):
        led = new_ledger(tmp_path / str(i))
        a, _ = led.propose(proposal(1), now=T0)
        path = tmp_path / str(i) / "sbx_1.db"
        go = threading.Barrier(2)
        outcome: dict[str, object] = {}

        def do_approve(path: Path, go: threading.Barrier, outcome: dict[str, object], a: Action) -> None:
            with Ledger.open(path) as mine:
                go.wait()
                try:
                    outcome["approve"] = approve(mine, a, now=ts(5))
                except GenerationClosed as exc:
                    outcome["approve"] = exc

        def do_close(path: Path, go: threading.Barrier, outcome: dict[str, object], a: Action) -> None:
            with Ledger.open(path) as mine:
                go.wait()
                outcome["close"] = mine.close_admission(closure_id="c", reason="reset", now=ts(5))

        threads = [threading.Thread(target=f, args=(path, go, outcome, a)) for f in (do_approve, do_close)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert "approve" in outcome and "close" in outcome
        state = led.action(a.action_id).state  # type: ignore[union-attr]
        closure = outcome["close"]
        assert isinstance(closure, Closure)
        if outcome["approve"] == "approved":
            seen.add("approval first")
            assert state == "Approved" and closure.expired == ()
            led.settle_next(worker_run_id=start_worker(led), now=ts(6))
            assert led.invariants(drained=True, acknowledged=[a.action_id]) == []
        else:
            seen.add("closure first")
            assert isinstance(outcome["approve"], GenerationClosed) and state == "Expired"
            assert closure.expired == (a.action_id,)
            assert led.invariants(drained=True) == []
        led.close()
    assert seen <= {"approval first", "closure first"} and seen  # both orders are legal; neither loses work


def test_checkpoint_reports_a_busy_reader_then_completes(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    for i in range(20):
        led.propose(proposal(i), now=T0)
    reader = db.connect(tmp_path / "sbx_1.db", busy_timeout_ms=500)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM action").fetchone()
    led.propose(proposal(99), now=T0)
    busy = led.checkpoint_truncate()
    assert not busy.complete
    reader.execute("COMMIT")
    done = led.checkpoint_truncate()
    assert done.complete
    assert (tmp_path / "sbx_1.db-wal").stat().st_size == 0


# ---- reads and the invariant checker ------------------------------------------------------------------------------


def test_reads_are_bounded_pages(tmp_path: Path) -> None:
    led = new_ledger(tmp_path, CLIENT_A)
    led.page_limit = 4
    first = led.actions()
    assert len(first) == 4
    nxt = led.actions(after=first[-1].action_id, limit=100)
    assert len(nxt) == 4 and nxt[0].action_id > first[-1].action_id
    assert len(led.events(limit=1000)) == 4
    assert not led.conn.in_transaction


def test_the_invariant_checker_catches_a_forged_entry(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    approve(led, a)
    led.conn.execute("DROP TRIGGER ledger_entry_needs_applied_receipt")
    led.conn.execute("PRAGMA foreign_keys = OFF")
    led.conn.execute(
        "INSERT INTO ledger_entry (action_id, account_id, line_id, amount_cents, created_at)"
        " VALUES (?, 'ACCT-1', 'L-1', 60000, 'x')",
        (a.action_id,),
    )
    problems = led.invariants()
    assert any("without an applied receipt" in p for p in problems)
    assert any("balance differs" in p for p in problems)


def test_the_invariant_checker_catches_an_unsettled_acknowledgement(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    approve(led, a)
    assert led.invariants(acknowledged=[a.action_id]) == []
    assert any("Approved action left" in p for p in led.invariants(drained=True))
    assert any("without a receipt" in p for p in led.invariants(drained=True, acknowledged=[a.action_id]))


def test_rejection_refuses_after_the_deadline(tmp_path: Path) -> None:
    led = new_ledger(tmp_path, deadline=ts(100))
    a, _ = led.propose(proposal(1), now=ts(1))
    with pytest.raises(DeadlinePassed):
        led.reject(a.action_id, generation=1, now=ts(500))
    assert led.action(a.action_id).state == "Waiting"  # type: ignore[union-attr]


def test_a_repeated_approval_of_a_refusal_returns_the_refusal(led: Ledger) -> None:
    a, _ = led.propose(proposal(1, line="L-R", amount=60_000, op="return_credit", account="ACCT-2"), now=T0)
    first = led.approve(a.action_id, generation=1, payload_digest=a.payload_digest, now=T0)
    again = led.approve(a.action_id, generation=1, payload_digest=a.payload_digest, now=T0)
    assert first.outcome == "refused" and again.outcome == "repeat" and again.action.reason == "line_already_returned"


def test_page_limits_are_explicit(led: Ledger) -> None:
    with pytest.raises(ValueError):
        led.actions(limit=0)
    with pytest.raises(ValueError):
        led.events(limit=-1)
