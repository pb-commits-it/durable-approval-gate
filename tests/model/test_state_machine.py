"""State-machine model test: random sequences of proposals, retries, approvals, rejections, settlements,
outside returns and closure, checked step by step against an independent model of the rules and against the
section 8 SQL invariants.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import Bundle, RuleBasedStateMachine, invariant, precondition, rule

from approval_gate.ledger import (
    ConflictingDecision,
    DigestMismatch,
    GenerationClosed,
    Ledger,
    Proposal,
)
from tests.helpers import SMALL, new_ledger, start_worker, ts

MIN_STEPS_BEFORE_CLOSE = 20
THRESHOLD = 50_000
CONFLICTS: list[int] = []


@dataclass
class LineModel:
    account: str
    invoiced: int
    credited: int = 0
    returned: bool = False


@dataclass
class ActionModel:
    proposal: Proposal
    state: str
    reason: str | None = None
    decided_at: str | None = None


class LedgerMachine(RuleBasedStateMachine):
    actions = Bundle("actions")

    def __init__(self) -> None:
        super().__init__()
        self.dir = Path(tempfile.mkdtemp(prefix="p07-model-"))
        self.led: Ledger = new_ledger(self.dir)
        self.worker = start_worker(self.led)
        self.clock = 0
        self.closed = False
        self.seq = 0
        self.lines = {ln.line_id: LineModel(ln.account_id, ln.invoiced_cents, 0, ln.returned) for ln in SMALL.lines}
        self.model: dict[str, ActionModel] = {}
        self.live: dict[str, tuple[str, int, str]] = {}  # action -> (line, amount, kind)
        self.balances = {a: 0 for a, _ in SMALL.accounts}
        self.acked: set[str] = set()
        self.steps = 0
        self.conflicts = 0

    def now(self) -> str:
        self.clock += 1
        return ts(self.clock)

    def live_return_lines(self) -> list[str]:
        return sorted({ln for ln, _, kind in self.live.values() if kind == "return"})

    # ---- the rules, written independently of the implementation ---------------------------------------------

    def refusal(self, p: Proposal) -> str | None:
        line = self.lines[p.line_id]
        if line.account != p.account_id:
            return "line_not_on_account"
        if p.operation == "return_credit":
            if line.returned:
                return "line_already_returned"
            if any(ln == p.line_id and kind == "return" for ln, _, kind in self.live.values()):
                return "return_already_reserved"
        reserved = sum(amount for ln, amount, _ in self.live.values() if ln == p.line_id)
        if line.credited + reserved + p.amount_cents > line.invoiced:
            return "exceeds_refundable_amount"
        return None

    def decide(self, action_id: str, now: str) -> None:
        m = self.model[action_id]
        reason = self.refusal(m.proposal)
        m.decided_at = now
        if reason is None:
            m.state = "Approved"
            kind = "credit" if m.proposal.operation == "credit" else "return"
            self.live[action_id] = (m.proposal.line_id, m.proposal.amount_cents, kind)
        else:
            m.state, m.reason = "Rejected", reason

    # ---- rules ----------------------------------------------------------------------------------------------

    @precondition(lambda self: not self.closed)
    @rule(
        target=actions,
        line=st.sampled_from(sorted(ln.line_id for ln in SMALL.lines)),
        amount=st.sampled_from([1, 10_000, 30_000, 49_999, 50_000, 60_000, 100_000]),
        op=st.sampled_from(["credit", "return_credit"]),
        wrong_account=st.booleans(),
    )
    def propose(self, line: str, amount: int, op: str, wrong_account: bool) -> str:
        self.steps += 1
        self.seq += 1
        account = self.lines[line].account
        if wrong_account:
            account = "ACCT-2" if account == "ACCT-1" else "ACCT-1"
        p = Proposal(f"req-{self.seq}", f"R-{self.seq}", f"T-{self.seq}", op, account, line, amount)
        now = self.now()
        a, created = self.led.propose(p, now=now)
        assert created
        self.model[a.action_id] = ActionModel(p, "Waiting")
        if amount < THRESHOLD:
            self.decide(a.action_id, now)
        return a.action_id

    @precondition(lambda self: self.closed)
    @rule()
    def propose_after_closure_is_refused(self) -> None:
        self.seq += 1
        p = Proposal(f"req-{self.seq}", "R-x", "T-x", "credit", "ACCT-1", "L-1", 1_000)
        try:
            self.led.propose(p, now=self.now())
            raise AssertionError("a proposal was admitted after closure")
        except GenerationClosed:
            pass

    @rule(a=actions)
    def retry_proposal(self, a: str) -> None:
        if a not in self.model:
            return
        p = self.model[a].proposal
        got, created = self.led.propose(p, now=self.now())
        assert not created and got.action_id == a
        try:
            self.led.propose(replace(p, amount_cents=p.amount_cents + 1), now=self.now())
            raise AssertionError("a changed payload under the same request id was accepted")
        except DigestMismatch:
            pass

    @rule(a=actions, tamper=st.booleans())
    def approve(self, a: str, tamper: bool) -> None:
        if a not in self.model:
            return
        m = self.model[a]
        current = self.led.action(a)
        assert current is not None
        digest = "f" * 64 if tamper else current.payload_digest
        now = self.now()
        try:
            d = self.led.approve(a, generation=1, payload_digest=digest, now=now)
        except DigestMismatch:
            assert tamper
            return
        except GenerationClosed:
            assert m.state == "Expired" or (m.state == "Waiting" and self.closed)
            return
        except ConflictingDecision:
            assert not tamper and m.state == "Rejected" and m.reason is None
            return
        assert not tamper
        if m.state == "Waiting":
            self.decide(a, now)
            assert d.outcome == ("approved" if m.state == "Approved" else "refused")
            if m.state == "Approved":
                self.acked.add(a)
        else:
            assert d.outcome == "repeat"

    @rule(a=actions)
    def reject(self, a: str) -> None:
        if a not in self.model:
            return
        m = self.model[a]
        try:
            d = self.led.reject(a, generation=1, now=self.now())
        except ConflictingDecision:
            assert m.state not in ("Waiting",) and not (m.state == "Rejected" and m.reason is None)
            return
        except GenerationClosed:
            assert m.state == "Expired"
            return
        if m.state == "Waiting":
            m.state, m.reason = "Rejected", None
            assert d.outcome == "refused"
        else:
            assert d.outcome == "repeat"

    @rule()
    def settle(self) -> None:
        self.steps += 1
        s = self.led.settle_next(worker_run_id=self.worker, now=self.now())
        pending = sorted((m.decided_at or "", aid) for aid, m in self.model.items() if m.state == "Approved")
        if not pending:
            assert s is None
            return
        _, aid = pending[0]
        assert s is not None and s.action_id == aid
        m = self.model[aid]
        p = m.proposal
        line = self.lines[p.line_id]
        del self.live[aid]
        if p.operation == "return_credit" and line.returned:
            m.state, m.reason = "DomainConflict", "line_already_returned"
            self.conflicts += 1
        elif line.credited + p.amount_cents > line.invoiced:
            m.state, m.reason = "DomainConflict", "exceeds_refundable_amount"
        else:
            m.state = "Applied"
            line.credited += p.amount_cents
            line.returned = line.returned or p.operation == "return_credit"
            self.balances[p.account_id] += p.amount_cents
        assert s.status == ("applied" if m.state == "Applied" else "rejected_domain_conflict")

    @precondition(lambda self: bool(self.live_return_lines()))
    @rule(data=st.data())
    def return_recorded_elsewhere(self, data: st.DataObject) -> None:
        """A pre-existing conflict (case R6): a line holding an approved return is returned outside the gate, so
        its settlement must become a DomainConflict with no ledger change."""
        line = data.draw(st.sampled_from(self.live_return_lines()))
        self.led.conn.execute("UPDATE order_line SET returned = 1 WHERE line_id = ?", (line,))
        self.lines[line].returned = True

    @precondition(lambda self: any(not ln.returned for ln in self.lines.values()))
    @rule(data=st.data())
    def unreserved_line_returned_elsewhere(self, data: st.DataObject) -> None:
        """A line returned outside the gate before any approval: later return approvals on it are refused."""
        candidates = sorted(k for k, v in self.lines.items() if not v.returned and k not in self.live_return_lines())
        if not candidates:
            return
        line = data.draw(st.sampled_from(candidates))
        self.led.conn.execute("UPDATE order_line SET returned = 1 WHERE line_id = ?", (line,))
        self.lines[line].returned = True

    @precondition(lambda self: not self.closed and self.steps >= MIN_STEPS_BEFORE_CLOSE)
    @rule()
    def close(self) -> None:
        c = self.led.close_admission(closure_id="c-1", reason="reset", now=self.now())
        self.closed = True
        expected = sorted(a for a, m in self.model.items() if m.state == "Waiting")
        assert list(c.expired) == expected
        for a in expected:
            self.model[a].state, self.model[a].reason = "Expired", "closure_reset"

    # ---- checked after every step -----------------------------------------------------------------------------

    @invariant()
    def database_matches_the_model(self) -> None:
        got = {a.action_id: (a.state, a.reason) for a in self.led.actions(limit=10_000)}
        want = {aid: (m.state, m.reason) for aid, m in self.model.items()}
        assert got == want
        t = self.led.totals()
        assert t["balances"] == self.balances
        rows = self.led.conn.execute("SELECT line_id, credited_cents, returned FROM order_line").fetchall()
        assert {r[0]: (r[1], bool(r[2])) for r in rows} == {k: (v.credited, v.returned) for k, v in self.lines.items()}
        assert t["ledger_total_cents"] == sum(self.balances.values())

    @invariant()
    def sql_invariants_hold(self) -> None:
        drained = not any(m.state == "Approved" for m in self.model.values())
        assert self.led.invariants(drained=drained, acknowledged=self.acked) == []

    def teardown(self) -> None:
        CONFLICTS.append(self.conflicts)
        self.led.close()
        shutil.rmtree(self.dir, ignore_errors=True)


LedgerMachine.TestCase.settings = settings(
    max_examples=200,
    stateful_step_count=35,
    deadline=None,
    suppress_health_check=[HealthCheck.filter_too_much, HealthCheck.too_slow],
)
TestLedgerStateMachine = LedgerMachine.TestCase


class _Seeded(LedgerMachine):
    pass


_Seeded.TestCase.settings = settings(
    max_examples=200,
    stateful_step_count=35,
    deadline=None,
    derandomize=True,
    database=None,
    suppress_health_check=[HealthCheck.filter_too_much, HealthCheck.too_slow],
)


def test_the_model_reaches_domain_conflicts() -> None:
    """Guard against a model that never exercises settlement conflicts (it must, to catch broken code).

    Derandomized, so this guard is about the generator and is never flaky."""
    CONFLICTS.clear()
    _Seeded.TestCase().runTest()
    assert sum(CONFLICTS) > 0, "no DomainConflict settled in any example"
