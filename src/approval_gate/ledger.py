"""Approval and settlement transactions on one (sandbox, generation) ledger file (D2, D3, D6; platform ADR 001).

Each public method is one ``BEGIN IMMEDIATE`` transaction, or one bounded read. The schema's triggers hold the
same invariants independently; when a trigger refuses something the code also checks, the code maps the
trigger's stable message to the same outcome.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from . import config, db
from .seed import SeedData
from .seed.client_a import FIRST_ACTION_NUMBER

State = Literal["Waiting", "Approved", "Applied", "DomainConflict", "Rejected", "Expired"]
STATES: tuple[State, ...] = ("Waiting", "Approved", "Applied", "DomainConflict", "Rejected", "Expired")
OPERATIONS = ("credit", "return_credit")
CLOSURE_REASONS = ("reset", "expiry", "schema_cutover")


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class LedgerError(Exception):
    """A refusal the API reports to the caller. Nothing it refused was acknowledged."""

    code = "ledger_error"


class NotFound(LedgerError):
    code = "not_found"


class UnknownTarget(LedgerError):
    code = "unknown_target"


class DigestMismatch(LedgerError):
    code = "digest_mismatch"


class StaleGeneration(LedgerError):
    code = "stale_generation"


class GenerationClosed(LedgerError):
    code = "generation_closed"


class DeadlinePassed(LedgerError):
    code = "deadline_passed"


class ConflictingDecision(LedgerError):
    code = "conflicting_decision"


class ActionBudget(LedgerError):
    """This generation already holds as many proposals as it may."""

    code = "action_budget"


class LedgerCorruption(db.StorageError):
    """Committed state breaks an invariant. Operational: it never becomes a conflict receipt."""


@dataclass(frozen=True)
class Proposal:
    client_request_id: str
    run_id: str
    ticket_id: str
    operation: str
    account_id: str
    line_id: str
    amount_cents: int


@dataclass(frozen=True)
class Meta:
    sandbox_id: str
    generation: int
    schema_major: int
    policy_version: str
    threshold_cents: int
    visitor_deadline: str
    admission_closed: bool
    closure_id: str | None
    closure_reason: str | None
    closed_at: str | None


@dataclass(frozen=True)
class Action:
    action_id: str
    client_request_id: str
    run_id: str
    ticket_id: str
    operation: str
    account_id: str
    line_id: str
    amount_cents: int
    currency: str
    policy_version: str
    payload_digest: str
    needs_person: bool
    state: State
    decided_by: str | None
    decided_at: str | None
    reason: str | None
    created_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Action:
        data = dict(row)
        data["needs_person"] = bool(data["needs_person"])
        return cls(**data)


@dataclass(frozen=True)
class Decision:
    """The outcome of an approval request. ``repeat`` means the decision was already on record."""

    action: Action
    outcome: Literal["approved", "refused", "repeat"]


@dataclass(frozen=True)
class Closure:
    closure_id: str
    reason: str
    expired: tuple[str, ...]
    already_closed: bool


@dataclass(frozen=True)
class Settlement:
    action_id: str
    status: Literal["applied", "rejected_domain_conflict"]
    reason: str | None
    entry_no: int | None


@dataclass(frozen=True)
class Checkpoint:
    busy: int
    log_frames: int
    checkpointed_frames: int

    @property
    def complete(self) -> bool:
        return self.busy == 0 and self.log_frames == self.checkpointed_frames


class SettleHooks(Protocol):
    """Test-only seam for the kill tests' pause points: before the settlement transaction begins (an approved
    action is waiting), just before its commit, and just after it. The production worker passes no hooks; the
    pause implementations live only in the test tree, and the release check refuses a wheel that carries them.
    """

    def before_begin(self) -> None: ...

    def before_commit(self, action_id: str) -> None: ...

    def after_commit(self, action_id: str) -> None: ...


def payload_digest(p: Proposal, policy_version: str, currency: str = config.CURRENCY) -> str:
    """SHA-256 over the proposal's immutable payload: what a person approves is exactly what gets settled."""
    body = {
        "account_id": p.account_id,
        "amount_cents": p.amount_cents,
        "currency": currency,
        "line_id": p.line_id,
        "operation": p.operation,
        "policy_version": policy_version,
        "run_id": p.run_id,
        "ticket_id": p.ticket_id,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


_TRIGGER_REFUSALS = {
    "line_not_on_account": "line_not_on_account",
    "exceeds_refundable_amount": "exceeds_refundable_amount",
    "line_already_returned": "line_already_returned",
    "UNIQUE constraint failed: reservation.line_id": "return_already_reserved",
}


class Ledger:
    """One open connection to one generation file."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        busy_timeout_ms: int = config.BUSY_TIMEOUT.value,
        page_limit: int = config.READ_PAGE_LIMIT.value,
    ) -> None:
        self.conn = conn
        self.busy_timeout_ms = busy_timeout_ms
        self.page_limit = page_limit

    @classmethod
    def open(cls, path: Path, *, create: bool = False, busy_timeout_ms: int = config.BUSY_TIMEOUT.value) -> Ledger:
        return cls(db.connect(path, busy_timeout_ms=busy_timeout_ms, create=create), busy_timeout_ms=busy_timeout_ms)

    def close(self) -> None:
        self.conn.close()

    def _page(self, limit: int | None) -> int:
        if limit is None:
            return self.page_limit
        if limit <= 0:
            raise ValueError("limit must be positive")
        return min(limit, self.page_limit)

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _write(self) -> Any:
        return db.write(self.conn, self.busy_timeout_ms)

    # ---- creation --------------------------------------------------------------------------------------------

    def create(self, *, sandbox_id: str, generation: int, visitor_deadline: str, seed: SeedData, now: str) -> bool:
        """Create the schema, the synthetic seed and the example proposals in one transaction.

        Returns False when the file already holds this generation (an interrupted creation either committed
        completely or left nothing, so a retry is safe). A file holding a different identity is refused.
        """
        with self._write():
            exists = self.conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
            if exists:
                meta = self._meta()
                if (meta.sandbox_id, meta.generation) != (sandbox_id, generation):
                    raise LedgerCorruption("generation file holds a different sandbox or generation")
                return False
            db.apply_schema(self.conn, "ledger_v1.sql")
            self.conn.execute(
                "INSERT INTO meta (id, sandbox_id, generation, schema_major, policy_version, threshold_cents,"
                " visitor_deadline) VALUES (1, ?, ?, ?, ?, ?, ?)",
                (
                    sandbox_id,
                    generation,
                    config.SCHEMA_MAJOR,
                    config.POLICY_VERSION,
                    config.THRESHOLD_CENTS,
                    visitor_deadline,
                ),
            )
            self.conn.executemany("INSERT INTO account (account_id, name) VALUES (?, ?)", seed.accounts)
            self.conn.executemany(
                "INSERT INTO account_balance (account_id, credited_cents) VALUES (?, 0)",
                [(a,) for a, _ in seed.accounts],
            )
            self.conn.executemany(
                "INSERT INTO order_line (line_id, account_id, sku, description, invoiced_cents, returned)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (ln.line_id, ln.account_id, ln.sku, ln.description, ln.invoiced_cents, int(ln.returned))
                    for ln in seed.lines
                ],
            )
            self._event(
                "generation.created",
                None,
                {
                    "sandbox_id": sandbox_id,
                    "generation": generation,
                    "policy_version": config.POLICY_VERSION,
                    "threshold_cents": config.THRESHOLD_CENTS,
                    "seed": seed.name,
                    "seed_generator_version": seed.generator_version,
                    "seed_sha256": seed.digest,
                },
                now,
            )
            meta = self._meta()
            returns_after = dict((run, line) for line, run in seed.external_returns)
            for example in seed.examples:
                self._propose(
                    Proposal(
                        example.client_request_id,
                        example.run_id,
                        example.ticket_id,
                        example.operation,
                        example.account_id,
                        example.line_id,
                        example.amount_cents,
                    ),
                    meta,
                    now,
                )
                line_id = returns_after.get(example.run_id)
                if line_id is not None:
                    self.conn.execute("UPDATE order_line SET returned = 1 WHERE line_id = ?", (line_id,))
                    self._event(
                        "seed.line_returned_elsewhere",
                        None,
                        {"line_id": line_id, "note": "synthetic seed: a return recorded outside this gate"},
                        now,
                    )
            return True

    # ---- reads -----------------------------------------------------------------------------------------------

    def _meta(self) -> Meta:
        row = self.conn.execute("SELECT * FROM meta WHERE id = 1").fetchone()
        if row is None:
            raise LedgerCorruption("generation file has no meta row")
        data = dict(row)
        data.pop("id")
        data["admission_closed"] = bool(data["admission_closed"])
        return Meta(**data)

    def meta(self) -> Meta:
        with db.read(self.conn):
            return self._meta()

    def _action(self, action_id: str) -> Action | None:
        row = self.conn.execute("SELECT * FROM action WHERE action_id = ?", (action_id,)).fetchone()
        return None if row is None else Action.from_row(row)

    def action(self, action_id: str) -> Action | None:
        with db.read(self.conn):
            return self._action(action_id)

    def actions(self, *, state: str | None = None, after: str | None = None, limit: int | None = None) -> list[Action]:
        """A bounded page of actions in id order, optionally filtered by state, starting after ``after``."""
        if state is not None and state not in STATES:
            raise ValueError(f"unknown state {state!r}")
        rows = db.fetch_page(
            self.conn,
            "SELECT * FROM action WHERE (? IS NULL OR state = ?) AND (? IS NULL OR action_id > ?) ORDER BY action_id",
            (state, state, after, after),
            limit=self._page(limit),
        )
        return [Action.from_row(r) for r in rows]

    def entries(self, *, after: int = 0, limit: int | None = None) -> list[dict[str, Any]]:
        rows = db.fetch_page(
            self.conn,
            "SELECT * FROM ledger_entry WHERE entry_no > ? ORDER BY entry_no",
            (after,),
            limit=self._page(limit),
        )
        return [dict(r) for r in rows]

    def receipts(self, *, after: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        rows = db.fetch_page(
            self.conn,
            "SELECT r.*, w.pid AS worker_pid, w.worker_instance_id FROM receipt r"
            " JOIN worker_run w ON w.worker_run_id = r.worker_run_id"
            " WHERE (? IS NULL OR r.action_id > ?) ORDER BY r.action_id",
            (after, after),
            limit=self._page(limit),
        )
        return [dict(r) for r in rows]

    def events(self, *, after: int = 0, limit: int | None = None) -> list[dict[str, Any]]:
        rows = db.fetch_page(
            self.conn,
            "SELECT seq, at, kind, action_id, detail FROM event WHERE seq > ? ORDER BY seq",
            (after,),
            limit=self._page(limit),
        )
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def totals(self) -> dict[str, Any]:
        """Counts and sums the console shows together, read in one snapshot so they agree."""
        with db.read(self.conn):
            states = dict(self.conn.execute("SELECT state, COUNT(*) FROM action GROUP BY state").fetchall())
            entries, total = self.conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM ledger_entry"
            ).fetchone()
            receipts = dict(
                self.conn.execute(
                    "SELECT settlement_status, COUNT(*) FROM receipt GROUP BY settlement_status"
                ).fetchall()
            )
            balances = dict(self.conn.execute("SELECT account_id, credited_cents FROM account_balance").fetchall())
            last_seq = self.conn.execute("SELECT COALESCE(MAX(seq), 0) FROM event").fetchone()[0]
        return {
            "states": {s: int(states.get(s, 0)) for s in STATES},
            "ledger_entries": int(entries),
            "ledger_total_cents": int(total),
            "receipts": {k: int(receipts.get(k, 0)) for k in ("applied", "rejected_domain_conflict")},
            "balances": {k: int(v) for k, v in sorted(balances.items())},
            "last_event_seq": int(last_seq),
        }

    # ---- proposals and decisions -----------------------------------------------------------------------------

    def propose(self, p: Proposal, *, now: str, max_actions: int | None = None) -> tuple[Action, bool]:
        """Record an immutable proposal. A retry with the same request id and payload returns the original.

        Returns ``(action, created)``. Below the threshold, policy v1 decides in the same transaction, through
        the same reservation path a person's approval uses.
        """
        with self._write():
            return self._propose(p, self._meta(), now, max_actions)

    def _propose(self, p: Proposal, meta: Meta, now: str, max_actions: int | None = None) -> tuple[Action, bool]:
        digest = payload_digest(p, meta.policy_version)
        row = self.conn.execute("SELECT * FROM action WHERE client_request_id = ?", (p.client_request_id,)).fetchone()
        if row is not None:
            existing = Action.from_row(row)
            if existing.payload_digest != digest:
                raise DigestMismatch("this request id was used for a different proposal")
            return existing, False
        if meta.admission_closed:
            raise GenerationClosed("this generation is closed")
        if now >= meta.visitor_deadline:
            raise DeadlinePassed("the sandbox's deadline has passed")
        if p.operation not in OPERATIONS:
            raise UnknownTarget(f"unknown operation {p.operation!r}")
        if p.amount_cents <= 0:
            raise UnknownTarget("amount must be positive")
        if not self.conn.execute("SELECT 1 FROM account WHERE account_id = ?", (p.account_id,)).fetchone():
            raise UnknownTarget("unknown account")
        if not self.conn.execute("SELECT 1 FROM order_line WHERE line_id = ?", (p.line_id,)).fetchone():
            raise UnknownTarget("unknown order line")
        count = self.conn.execute("SELECT COUNT(*) FROM action").fetchone()[0]
        if max_actions is not None and count >= max_actions:
            raise ActionBudget(f"this generation already holds {count} proposals")
        action_id = f"A-{FIRST_ACTION_NUMBER + int(count)}"
        needs_person = p.amount_cents >= meta.threshold_cents
        self.conn.execute(
            "INSERT INTO action (action_id, client_request_id, run_id, ticket_id, operation, account_id, line_id,"
            " amount_cents, currency, policy_version, payload_digest, needs_person, state, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Waiting', ?)",
            (
                action_id,
                p.client_request_id,
                p.run_id,
                p.ticket_id,
                p.operation,
                p.account_id,
                p.line_id,
                p.amount_cents,
                config.CURRENCY,
                meta.policy_version,
                digest,
                int(needs_person),
                now,
            ),
        )
        self._event(
            "action.proposed",
            action_id,
            {
                "run_id": p.run_id,
                "ticket_id": p.ticket_id,
                "operation": p.operation,
                "account_id": p.account_id,
                "line_id": p.line_id,
                "amount_cents": p.amount_cents,
                "needs_person": needs_person,
            },
            now,
        )
        action = self._action(action_id)
        assert action is not None
        if not needs_person:
            action = self._decide(action, "policy", now)[0]
        return action, True

    def approve(self, action_id: str, *, generation: int, payload_digest: str, now: str) -> Decision:
        """A person's approval: one ``BEGIN IMMEDIATE`` that checks, reserves, decides and logs, or refuses."""
        with self._write():
            meta = self._meta()
            if meta.generation != generation:
                raise StaleGeneration("the request names another generation")
            action = self._action(action_id)
            if action is None:
                raise NotFound("no such action in this generation")
            if action.payload_digest != payload_digest:
                raise DigestMismatch("the payload you approved is not this action's payload")
            if action.state == "Expired":
                raise GenerationClosed("this action expired when its generation closed")
            if action.state == "Rejected" and action.reason is None:
                raise ConflictingDecision(f"{action_id} was rejected by the visitor")
            if action.state != "Waiting":
                return Decision(action, "repeat")  # the recorded approval, or the recorded refusal with its reason
            if meta.admission_closed:
                raise GenerationClosed("this generation is closed")
            if now >= meta.visitor_deadline:
                raise DeadlinePassed("the sandbox's deadline has passed")
            decided, approved = self._decide(action, "visitor", now)
            return Decision(decided, "approved" if approved else "refused")

    def _refusal(self, action: Action) -> str | None:
        line = self.conn.execute("SELECT * FROM order_line WHERE line_id = ?", (action.line_id,)).fetchone()
        if line is None:
            raise LedgerCorruption("action names a missing order line")
        if line["account_id"] != action.account_id:
            return "line_not_on_account"
        if action.operation == "return_credit":
            if line["returned"]:
                return "line_already_returned"
            if self.conn.execute(
                "SELECT 1 FROM reservation WHERE line_id = ? AND kind = 'return' AND status = 'live'",
                (action.line_id,),
            ).fetchone():
                return "return_already_reserved"
        reserved = self.conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM reservation WHERE line_id = ? AND status = 'live'",
            (action.line_id,),
        ).fetchone()[0]
        if line["credited_cents"] + reserved + action.amount_cents > line["invoiced_cents"]:
            return "exceeds_refundable_amount"
        return None

    def _decide(self, action: Action, by: Literal["visitor", "policy"], now: str) -> tuple[Action, bool]:
        """Reserve and approve, or refuse with a reason and reserve nothing. Caller holds the write lock."""
        reason = self._refusal(action)
        if reason is None:
            kind = "credit" if action.operation == "credit" else "return"
            try:
                self.conn.execute(
                    "INSERT INTO reservation (action_id, line_id, kind, amount_cents, status, created_at)"
                    " VALUES (?, ?, ?, ?, 'live', ?)",
                    (action.action_id, action.line_id, kind, action.amount_cents, now),
                )
            except sqlite3.IntegrityError as exc:
                reason = next((v for k, v in _TRIGGER_REFUSALS.items() if k in str(exc)), None)
                if reason is None:
                    raise
        if reason is not None:
            self.conn.execute(
                "UPDATE action SET state = 'Rejected', decided_by = ?, decided_at = ?, reason = ? WHERE action_id = ?",
                (by, now, reason, action.action_id),
            )
            self._event("action.rejected", action.action_id, {"by": by, "reason": reason, "at_approval": True}, now)
        else:
            self.conn.execute(
                "UPDATE action SET state = 'Approved', decided_by = ?, decided_at = ? WHERE action_id = ?",
                (by, now, action.action_id),
            )
            self._event(
                "action.approved",
                action.action_id,
                {"by": by, "amount_cents": action.amount_cents, "reserved": True},
                now,
            )
        decided = self._action(action.action_id)
        assert decided is not None
        return decided, reason is None

    def reject(self, action_id: str, *, generation: int, now: str) -> Decision:
        """A person's rejection. Repeating it returns the recorded decision; any other prior decision is a conflict."""
        with self._write():
            meta = self._meta()
            if meta.generation != generation:
                raise StaleGeneration("the request names another generation")
            action = self._action(action_id)
            if action is None:
                raise NotFound("no such action in this generation")
            if action.state == "Rejected" and action.decided_by == "visitor" and action.reason is None:
                return Decision(action, "repeat")
            if action.state == "Expired" or (action.state == "Waiting" and meta.admission_closed):
                raise GenerationClosed("this generation is closed")
            if action.state != "Waiting":
                raise ConflictingDecision(f"{action_id} is already {action.state}")
            if now >= meta.visitor_deadline:
                raise DeadlinePassed("the sandbox's deadline has passed")
            self.conn.execute(
                "UPDATE action SET state = 'Rejected', decided_by = 'visitor', decided_at = ? WHERE action_id = ?",
                (now, action_id),
            )
            self._event("action.rejected", action_id, {"by": "visitor", "at_approval": False}, now)
            decided = self._action(action_id)
            assert decided is not None
            return Decision(decided, "refused")

    # ---- closure -----------------------------------------------------------------------------------------------

    def close_admission(self, *, closure_id: str, reason: str, now: str) -> Closure:
        """Closure step 1: close admission and expire every Waiting action, in this generation's own file.

        This commit is the authoritative closure point. Approved actions are never touched here; they drain.
        """
        if reason not in CLOSURE_REASONS:
            raise ValueError(f"unknown closure reason {reason!r}")
        with self._write():
            meta = self._meta()
            if meta.admission_closed:
                assert meta.closure_id is not None and meta.closure_reason is not None
                return Closure(meta.closure_id, meta.closure_reason, (), already_closed=True)
            self.conn.execute(
                "UPDATE meta SET admission_closed = 1, closure_id = ?, closure_reason = ?, closed_at = ? WHERE id = 1",
                (closure_id, reason, now),
            )
            waiting = [
                r[0]
                for r in self.conn.execute(
                    "SELECT action_id FROM action WHERE state = 'Waiting' ORDER BY action_id"
                ).fetchall()
            ]
            for action_id in waiting:
                self.conn.execute(
                    "UPDATE action SET state = 'Expired', reason = ? WHERE action_id = ?",
                    (f"closure_{reason}", action_id),
                )
                self._event("action.expired", action_id, {"closure_id": closure_id, "reason": reason}, now)
            approved = self.conn.execute("SELECT COUNT(*) FROM action WHERE state = 'Approved'").fetchone()[0]
            self._event(
                "generation.closed",
                None,
                {
                    "closure_id": closure_id,
                    "reason": reason,
                    "expired": len(waiting),
                    "approved_to_drain": approved,
                },
                now,
            )
            return Closure(closure_id, reason, tuple(waiting), already_closed=False)

    def approved_count(self) -> int:
        with db.read(self.conn):
            return int(self.conn.execute("SELECT COUNT(*) FROM action WHERE state = 'Approved'").fetchone()[0])

    def checkpoint_truncate(self) -> Checkpoint:
        """Closure step 4: ``PRAGMA wal_checkpoint(TRUNCATE)``, returned for the caller to check, never assumed."""
        if self.conn.in_transaction:
            raise db.StorageError("checkpoint needs no open transaction on this connection")
        busy, log, done = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return Checkpoint(int(busy), int(log), int(done))

    # ---- workers and settlement ------------------------------------------------------------------------------

    def record_worker_start(self, *, instance_id: str, pid: int, start_ticks: int, now: str) -> int:
        with self._write():
            cur = self.conn.execute(
                "INSERT INTO worker_run (worker_instance_id, pid, start_ticks, started_at) VALUES (?, ?, ?, ?)",
                (instance_id, pid, start_ticks, now),
            )
            run_id = int(cur.lastrowid or 0)
            self._event(
                "worker.started",
                None,
                {"worker_run_id": run_id, "instance": instance_id, "pid": pid, "start_ticks": start_ticks},
                now,
            )
            return run_id

    def record_worker_exit(
        self, worker_run_id: int, *, exit_signal: int | None, exit_code: int | None, now: str, why: str
    ) -> None:
        with self._write():
            row = self.conn.execute(
                "SELECT pid, start_ticks, worker_instance_id FROM worker_run WHERE worker_run_id = ?",
                (worker_run_id,),
            ).fetchone()
            if row is None:
                raise LedgerCorruption("no such worker run")
            self.conn.execute(
                "UPDATE worker_run SET exited_at = ?, exit_signal = ?, exit_code = ? WHERE worker_run_id = ?",
                (now, exit_signal, exit_code, worker_run_id),
            )
            self._event(
                "worker.exited",
                None,
                {
                    "worker_run_id": worker_run_id,
                    "instance": row["worker_instance_id"],
                    "pid": row["pid"],
                    "start_ticks": row["start_ticks"],
                    "exit_signal": exit_signal,
                    "exit_code": exit_code,
                    "why": why,
                },
                now,
            )

    def settle_next(self, *, worker_run_id: int, now: str, hooks: SettleHooks | None = None) -> Settlement | None:
        """Settle the oldest Approved action into exactly one receipt, in one transaction, or return None.

        ``applied``: consume the reservation, write the receipt, one ledger entry, the line and the balance.
        ``rejected_domain_conflict``: release the reservation, write the receipt with a stable reason, and change
        no ledger or balance. Anything else that goes wrong is operational: it raises and commits nothing.

        With ``hooks`` (the test build only), the transaction begins only after ``before_begin`` was called for
        work this pass saw. An approval that commits between that check and ``BEGIN IMMEDIATE`` is left for the
        next pass (the wake or the poll), so no settlement ever skips the ``before_begin`` pause point.
        """
        if hooks is not None:
            if self.approved_count() == 0:
                return None
            hooks.before_begin()
        with self._write():
            row = self.conn.execute(
                "SELECT * FROM action WHERE state = 'Approved' ORDER BY decided_at, action_id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            action = Action.from_row(row)
            if not self.conn.execute(
                "SELECT 1 FROM reservation WHERE action_id = ? AND status = 'live'", (action.action_id,)
            ).fetchone():
                raise LedgerCorruption(f"{action.action_id} is Approved without a live reservation")
            if not self.conn.execute(
                "SELECT 1 FROM worker_run WHERE worker_run_id = ? AND exited_at IS NULL", (worker_run_id,)
            ).fetchone():
                raise LedgerCorruption("settling worker run is unknown or already exited")
            line = self.conn.execute("SELECT * FROM order_line WHERE line_id = ?", (action.line_id,)).fetchone()
            conflict = self._settle_conflict(action, line)
            if conflict is not None:
                self.conn.execute(
                    "UPDATE reservation SET status = 'released', settled_at = ? WHERE action_id = ?",
                    (now, action.action_id),
                )
                self.conn.execute(
                    "INSERT INTO receipt (action_id, settlement_status, reason, worker_run_id, settled_at)"
                    " VALUES (?, 'rejected_domain_conflict', ?, ?, ?)",
                    (action.action_id, conflict, worker_run_id, now),
                )
                self._event(
                    "action.domain_conflict",
                    action.action_id,
                    {
                        "receipt": "rejected_domain_conflict",
                        "reason": conflict,
                        "worker_run_id": worker_run_id,
                    },
                    now,
                )
                self.conn.execute(
                    "UPDATE action SET state = 'DomainConflict', reason = ? WHERE action_id = ?",
                    (conflict, action.action_id),
                )
                result = Settlement(action.action_id, "rejected_domain_conflict", conflict, None)
            else:
                self.conn.execute(
                    "UPDATE reservation SET status = 'consumed', settled_at = ? WHERE action_id = ?",
                    (now, action.action_id),
                )
                self.conn.execute(
                    "INSERT INTO receipt (action_id, settlement_status, reason, worker_run_id, settled_at)"
                    " VALUES (?, 'applied', NULL, ?, ?)",
                    (action.action_id, worker_run_id, now),
                )
                cur = self.conn.execute(
                    "INSERT INTO ledger_entry (action_id, account_id, line_id, amount_cents, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (action.action_id, action.account_id, action.line_id, action.amount_cents, now),
                )
                entry_no = int(cur.lastrowid or 0)
                self.conn.execute(
                    "UPDATE order_line SET credited_cents = credited_cents + ?,"
                    " returned = CASE WHEN ? = 'return_credit' THEN 1 ELSE returned END WHERE line_id = ?",
                    (action.amount_cents, action.operation, action.line_id),
                )
                self.conn.execute(
                    "UPDATE account_balance SET credited_cents = credited_cents + ? WHERE account_id = ?",
                    (action.amount_cents, action.account_id),
                )
                self._event(
                    "action.applied",
                    action.action_id,
                    {
                        "receipt": "applied",
                        "entry_no": entry_no,
                        "amount_cents": action.amount_cents,
                        "account_id": action.account_id,
                        "worker_run_id": worker_run_id,
                    },
                    now,
                )
                self.conn.execute("UPDATE action SET state = 'Applied' WHERE action_id = ?", (action.action_id,))
                result = Settlement(action.action_id, "applied", None, entry_no)
            if hooks is not None:
                hooks.before_commit(action.action_id)
        if hooks is not None:
            hooks.after_commit(result.action_id)
        return result

    @staticmethod
    def _settle_conflict(action: Action, line: sqlite3.Row | None) -> str | None:
        """Deterministic domain conflicts at settlement time. Each is terminal and never retried."""
        if line is None:
            raise LedgerCorruption("action names a missing order line")
        if line["account_id"] != action.account_id:
            return "line_not_on_account"
        if action.operation == "return_credit" and line["returned"]:
            return "line_already_returned"
        if line["credited_cents"] + action.amount_cents > line["invoiced_cents"]:
            return "exceeds_refundable_amount"
        return None

    # ---- events and invariants -------------------------------------------------------------------------------

    def _event(self, kind: str, action_id: str | None, detail: dict[str, Any], now: str) -> None:
        body = json.dumps(detail, sort_keys=True, separators=(",", ":"))
        if len(body.encode()) > config.EVENT_DETAIL_BYTES.value:
            raise ValueError(f"event detail for {kind} exceeds {config.EVENT_DETAIL_BYTES.value} bytes")
        self.conn.execute(
            "INSERT INTO event (at, kind, action_id, detail) VALUES (?, ?, ?, ?)",
            (now, kind, action_id, body),
        )

    def invariants(self, *, drained: bool = False, acknowledged: Iterable[str] = ()) -> list[str]:
        """The section 8 SQL invariants. Returns a list of violations; empty means every one holds."""
        checks: list[tuple[str, str]] = [
            (
                "ledger entry without an applied receipt",
                "SELECT l.action_id FROM ledger_entry l LEFT JOIN receipt r ON r.action_id = l.action_id"
                " AND r.settlement_status = 'applied' WHERE r.action_id IS NULL",
            ),
            (
                "more than one ledger entry for an action",
                "SELECT action_id FROM ledger_entry GROUP BY action_id HAVING COUNT(*) > 1",
            ),
            (
                "conflict receipt with a ledger entry",
                "SELECT r.action_id FROM receipt r JOIN ledger_entry l ON l.action_id = r.action_id"
                " WHERE r.settlement_status = 'rejected_domain_conflict'",
            ),
            (
                "balance differs from its ledger sum",
                "SELECT a.account_id FROM account a LEFT JOIN account_balance b ON b.account_id = a.account_id"
                " LEFT JOIN (SELECT account_id, SUM(amount_cents) s FROM ledger_entry GROUP BY account_id) l"
                " ON l.account_id = a.account_id WHERE b.account_id IS NULL OR b.credited_cents != COALESCE(l.s, 0)",
            ),
            (
                "line credit differs from its ledger sum",
                "SELECT o.line_id FROM order_line o LEFT JOIN (SELECT line_id, SUM(amount_cents) s"
                " FROM ledger_entry GROUP BY line_id) l ON l.line_id = o.line_id"
                " WHERE o.credited_cents != COALESCE(l.s, 0)",
            ),
            (
                "Applied without exactly one applied receipt and one entry",
                "SELECT a.action_id FROM action a WHERE a.state = 'Applied' AND NOT ("
                " (SELECT COUNT(*) FROM receipt r"
                " WHERE r.action_id = a.action_id AND r.settlement_status = 'applied') = 1"
                " AND (SELECT COUNT(*) FROM ledger_entry l WHERE l.action_id = a.action_id) = 1)",
            ),
            (
                "DomainConflict without its conflict receipt",
                "SELECT a.action_id FROM action a WHERE a.state = 'DomainConflict' AND NOT EXISTS"
                " (SELECT 1 FROM receipt r WHERE r.action_id = a.action_id"
                " AND r.settlement_status = 'rejected_domain_conflict')",
            ),
            (
                "receipt or entry for an action that never reached Approved",
                "SELECT r.action_id FROM receipt r JOIN action a ON a.action_id = r.action_id"
                " WHERE a.state NOT IN ('Applied', 'DomainConflict')",
            ),
            (
                "reservation state differs from its action",
                "SELECT a.action_id FROM action a LEFT JOIN reservation v ON v.action_id = a.action_id WHERE"
                " (a.state = 'Approved' AND (v.status IS NULL OR v.status != 'live'))"
                " OR (a.state = 'Applied' AND (v.status IS NULL OR v.status != 'consumed'))"
                " OR (a.state = 'DomainConflict' AND (v.status IS NULL OR v.status != 'released'))"
                " OR (a.state IN ('Waiting', 'Rejected', 'Expired') AND v.action_id IS NOT NULL)",
            ),
            (
                "Waiting action in a closed generation",
                "SELECT a.action_id FROM action a, meta m WHERE m.admission_closed = 1 AND a.state = 'Waiting'",
            ),
        ]
        if drained:
            checks.append(("Approved action left after drain", "SELECT action_id FROM action WHERE state = 'Approved'"))
        problems: list[str] = []
        with db.read(self.conn):
            for label, sql in checks:
                rows = self.conn.execute(sql).fetchall()
                if rows:
                    problems.append(f"{label}: {', '.join(str(r[0]) for r in rows)}")
            acked = sorted(set(acknowledged))
            if acked:
                marks = ",".join("?" * len(acked))
                settled = {
                    r[0]
                    for r in self.conn.execute(
                        f"SELECT action_id FROM receipt WHERE action_id IN ({marks})", acked
                    ).fetchall()
                }
                pending = {
                    r[0]
                    for r in self.conn.execute(
                        f"SELECT action_id FROM action WHERE state = 'Approved' AND action_id IN ({marks})",
                        acked,
                    ).fetchall()
                }
                missing = [a for a in acked if a not in settled and (drained or a not in pending)]
                if missing:
                    problems.append(f"acknowledged approval without a receipt: {', '.join(missing)}")
        return problems
