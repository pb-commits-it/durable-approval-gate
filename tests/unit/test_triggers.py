"""Each trigger refuses its bad case on its own, with the code bypassed (direct SQL on the generation file)."""

import sqlite3
from pathlib import Path

import pytest

from approval_gate.ledger import Ledger
from tests.helpers import T0, approve, new_ledger, proposal, start_worker


def raises(led: Ledger, sql: str, params: tuple[object, ...], message: str) -> None:
    with pytest.raises(sqlite3.IntegrityError, match=message):
        led.conn.execute(sql, params)


@pytest.fixture
def led(tmp_path: Path) -> Ledger:
    return new_ledger(tmp_path)


def settled(led: Ledger) -> str:
    a, _ = led.propose(proposal(1, amount=60_000), now=T0)
    approve(led, a)
    w = start_worker(led)
    s = led.settle_next(worker_run_id=w, now=T0)
    assert s is not None and s.status == "applied"
    return a.action_id


def test_events_are_append_only(led: Ledger) -> None:
    raises(led, "UPDATE event SET kind = 'x'", (), "event_is_append_only")
    raises(led, "DELETE FROM event", (), "event_is_append_only")


def test_receipts_and_ledger_entries_are_append_only(led: Ledger) -> None:
    aid = settled(led)
    raises(led, "UPDATE receipt SET settled_at = 'x' WHERE action_id = ?", (aid,), "receipt_is_append_only")
    raises(led, "DELETE FROM receipt WHERE action_id = ?", (aid,), "receipt_is_append_only")
    raises(led, "UPDATE ledger_entry SET amount_cents = 1", (), "ledger_is_append_only")
    raises(led, "DELETE FROM ledger_entry", (), "ledger_is_append_only")


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("amount_cents", 1),
        ("line_id", "L-2"),
        ("account_id", "ACCT-2"),
        ("payload_digest", "x"),
        ("client_request_id", "other"),
        ("operation", "return_credit"),
        ("policy_version", "v2"),
    ],
)
def test_action_payload_is_immutable(led: Ledger, column: str, value: object) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    raises(
        led,
        f"UPDATE action SET {column} = ?, state = 'Rejected', decided_by = 'visitor', decided_at = 'x'"
        " WHERE action_id = ?",
        (value, a.action_id),
        "action_payload_is_immutable",
    )


def test_actions_are_never_deleted(led: Ledger) -> None:
    led.propose(proposal(1), now=T0)
    raises(led, "DELETE FROM action", (), "actions_are_permanent")


@pytest.mark.parametrize(
    ("start", "to"),
    [
        ("Waiting", "Applied"),
        ("Waiting", "DomainConflict"),
        ("Waiting", "Waiting"),
        ("Approved", "Rejected"),
        ("Approved", "Expired"),
        ("Approved", "Waiting"),
        ("Applied", "Approved"),
        ("Rejected", "Approved"),
        ("Applied", "DomainConflict"),
    ],
)
def test_only_the_five_transitions_are_allowed(led: Ledger, start: str, to: str) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    if start in ("Approved", "Applied"):
        approve(led, a)
    if start == "Applied":
        led.settle_next(worker_run_id=start_worker(led), now=T0)
    if start == "Rejected":
        led.reject(a.action_id, generation=1, now=T0)
    raises(
        led,
        "UPDATE action SET state = ? WHERE action_id = ?",
        (to, a.action_id),
        "action_transition_not_allowed",
    )


def test_no_insert_or_approval_after_closure(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    led.close_admission(closure_id="c", reason="reset", now=T0)
    raises(
        led,
        "INSERT INTO action (action_id, client_request_id, run_id, ticket_id, operation, account_id, line_id,"
        " amount_cents, currency, policy_version, payload_digest, needs_person, state, created_at)"
        " VALUES ('A-9', 'r9', 'R', 'T', 'credit', 'ACCT-1', 'L-1', 100, 'USD', 'v1', 'd', 0, 'Waiting', 'x')",
        (),
        "admission_closed",
    )
    raises(
        led,
        "INSERT INTO reservation (action_id, line_id, kind, amount_cents, status, created_at)"
        " VALUES (?, 'L-1', 'credit', 60000, 'live', 'x')",
        (a.action_id,),
        "admission_closed|reservation_must_match_waiting_action",
    )


def test_closure_is_final(led: Ledger) -> None:
    led.close_admission(closure_id="c", reason="expiry", now=T0)
    raises(led, "UPDATE meta SET admission_closed = 0", (), "closure_is_final")
    raises(led, "UPDATE meta SET closure_id = 'other'", (), "closure_is_final")
    raises(led, "UPDATE meta SET threshold_cents = 1", (), "meta_identity_is_fixed")


def test_expiry_needs_closure_and_approval_needs_a_reservation(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    raises(led, "UPDATE action SET state = 'Expired' WHERE action_id = ?", (a.action_id,), "expiry_needs_closure")
    raises(
        led,
        "UPDATE action SET state = 'Approved', decided_by = 'visitor', decided_at = 'x' WHERE action_id = ?",
        (a.action_id,),
        "approval_needs_live_reservation",
    )


def test_policy_cannot_approve_at_or_above_the_threshold(led: Ledger) -> None:
    a, _ = led.propose(proposal(1, amount=50_000), now=T0)
    assert a.needs_person and a.state == "Waiting"
    led.conn.execute(
        "INSERT INTO reservation (action_id, line_id, kind, amount_cents, status, created_at)"
        " VALUES (?, 'L-1', 'credit', 50000, 'live', 'x')",
        (a.action_id,),
    )
    raises(
        led,
        "UPDATE action SET state = 'Approved', decided_by = 'policy', decided_at = 'x' WHERE action_id = ?",
        (a.action_id,),
        "policy_cannot_approve_above_threshold",
    )


def test_reservation_capacity_and_single_live_return(led: Ledger) -> None:
    a, _ = led.propose(proposal(1, amount=70_000, line="L-2"), now=T0)
    raises(
        led,
        "INSERT INTO reservation (action_id, line_id, kind, amount_cents, status, created_at)"
        " VALUES (?, 'L-2', 'credit', 70000, 'live', 'x')",
        (a.action_id,),
        "exceeds_refundable_amount",
    )
    r1, _ = led.propose(proposal(2, line="L-3", amount=10_000, op="return_credit", account="ACCT-2"), now=T0)
    r2, _ = led.propose(proposal(3, line="L-3", amount=10_000, op="return_credit", account="ACCT-2"), now=T0)
    assert r1.state == "Approved"
    raises(
        led,
        "INSERT INTO reservation (action_id, line_id, kind, amount_cents, status, created_at)"
        " VALUES (?, 'L-3', 'return', 10000, 'live', 'x')",
        (r2.action_id,),
        "reservation_must_match_waiting_action|UNIQUE constraint failed",
    )


def test_return_reservation_refused_on_a_returned_line(led: Ledger) -> None:
    a, _ = led.propose(proposal(1, line="L-R", amount=60_000, op="return_credit", account="ACCT-2"), now=T0)
    assert a.state == "Waiting"
    raises(
        led,
        "INSERT INTO reservation (action_id, line_id, kind, amount_cents, status, created_at)"
        " VALUES (?, 'L-R', 'return', 60000, 'live', 'x')",
        (a.action_id,),
        "line_already_returned",
    )


def test_ledger_entry_needs_an_applied_receipt(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    approve(led, a)
    raises(
        led,
        "INSERT INTO ledger_entry (action_id, account_id, line_id, amount_cents, created_at)"
        " VALUES (?, 'ACCT-1', 'L-1', 60000, 'x')",
        (a.action_id,),
        "FOREIGN KEY constraint failed|ledger_entry_needs_applied_receipt",
    )


def test_receipt_needs_an_approved_action(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    w = start_worker(led)
    raises(
        led,
        "INSERT INTO receipt (action_id, settlement_status, worker_run_id, settled_at) VALUES (?, 'applied', ?, 'x')",
        (a.action_id, w),
        "receipt_needs_approved_action",
    )


def test_applied_needs_its_receipt_entry_and_consumed_reservation(led: Ledger) -> None:
    a, _ = led.propose(proposal(1), now=T0)
    approve(led, a)
    raises(
        led,
        "UPDATE action SET state = 'Applied' WHERE action_id = ?",
        (a.action_id,),
        "applied_needs_receipt_entry_and_consumed_reservation",
    )


def test_event_detail_must_be_bounded_json(led: Ledger) -> None:
    raises(
        led,
        "INSERT INTO event (at, kind, detail) VALUES ('x', 'k', 'not json')",
        (),
        "CHECK constraint failed",
    )
    raises(led, "INSERT INTO event (at, kind, detail) VALUES ('x', 'k', '[1]')", (), "CHECK constraint failed")
    big = '{"a":"' + "x" * 3000 + '"}'
    raises(led, "INSERT INTO event (at, kind, detail) VALUES ('x', 'k', ?)", (big,), "CHECK constraint failed")


def test_worker_run_exit_is_recorded_once(led: Ledger) -> None:
    w = start_worker(led)
    led.record_worker_exit(w, exit_signal=9, exit_code=None, now=T0, why="test")
    raises(
        led,
        "UPDATE worker_run SET exit_signal = 15 WHERE worker_run_id = ?",
        (w,),
        "worker_run_exit_recorded_once",
    )
    raises(led, "UPDATE worker_run SET pid = 1 WHERE worker_run_id = ?", (w,), "worker_run_exit_recorded_once")


def test_code_and_trigger_agree_when_the_code_check_is_skipped(led: Ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the code's own capacity check disabled, the trigger still refuses, and the refusal is recorded."""
    a, _ = led.propose(proposal(1, amount=70_000, line="L-2"), now=T0)
    monkeypatch.setattr(Ledger, "_refusal", lambda self, action: None)
    d = led.approve(a.action_id, generation=1, payload_digest=a.payload_digest, now=T0)
    assert d.outcome == "refused"
    assert d.action.state == "Rejected" and d.action.reason == "exceeds_refundable_amount"
    assert led.conn.execute("SELECT COUNT(*) FROM reservation").fetchone()[0] == 0


def test_every_table_is_strict(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    tables = led.conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall()
    assert tables
    assert all(r["sql"].rstrip().endswith("STRICT") for r in tables), [r["name"] for r in tables]
    with pytest.raises(sqlite3.IntegrityError):
        led.conn.execute("UPDATE order_line SET invoiced_cents = 'lots' WHERE line_id = 'L-1'")


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        (
            "REPLACE INTO meta (id, sandbox_id, generation, schema_major, policy_version, threshold_cents,"
            " visitor_deadline, admission_closed) VALUES (1, 'sbx-test', 1, 1, 'v1', 50000, '2999', 0)",
            "meta_is_permanent",
        ),
        (
            "INSERT OR REPLACE INTO event (seq, at, kind, detail) VALUES (1, 'y', 'forged', '{}')",
            "event_is_append_only",
        ),
    ],
)
def test_replace_cannot_reopen_a_generation_or_overwrite_events(led: Ledger, sql: str, message: str) -> None:
    led.close_admission(closure_id="c1", reason="reset", now=T0)
    raises(led, sql, (), message)
    assert led.meta().admission_closed and led.meta().closure_id == "c1"


def test_replace_cannot_overwrite_a_ledger_entry_or_receipt(led: Ledger) -> None:
    aid = settled(led)
    raises(
        led,
        "REPLACE INTO ledger_entry (entry_no, action_id, account_id, line_id, amount_cents, created_at)"
        " VALUES (1, ?, 'ACCT-1', 'L-1', 60000, 'TAMPERED')",
        (aid,),
        "ledger_is_append_only",
    )
    raises(
        led,
        "REPLACE INTO receipt (action_id, settlement_status, reason, worker_run_id, settled_at)"
        " VALUES (?, 'applied', NULL, 1, 'TAMPERED')",
        (aid,),
        "receipt_is_append_only|receipt_needs_approved_action",  # refused either way
    )


def test_a_reservation_on_another_accounts_line_is_refused(led: Ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    a, _ = led.propose(proposal(1, line="L-2", amount=50_000, account="ACCT-2"), now=T0)
    monkeypatch.setattr(Ledger, "_refusal", lambda self, action: None)
    d = led.approve(a.action_id, generation=1, payload_digest=a.payload_digest, now=T0)
    assert d.outcome == "refused" and d.action.reason == "line_not_on_account"


def test_meta_closure_fields_come_with_admission_closed(led: Ledger) -> None:
    raises(led, "UPDATE meta SET closure_id = 'x'", (), "CHECK constraint failed")
