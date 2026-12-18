"""Shared test helpers: small synthetic seeds and an open ledger in a temporary directory."""

from __future__ import annotations

import os
from pathlib import Path

from approval_gate.ledger import Action, Ledger, Proposal
from approval_gate.seed import Line, SeedData

FAR = "2999-01-01T00:00:00.000Z"
T0 = "2026-01-01T00:00:00.000Z"

SMALL = SeedData(
    name="test-small",
    generator_version=1,
    accounts=(("ACCT-1", "Synthetic customer 1"), ("ACCT-2", "Synthetic customer 2")),
    lines=(
        Line("L-1", "ACCT-1", "SKU-1", "Bearing", 100_000),
        Line("L-2", "ACCT-1", "SKU-2", "Belt", 60_000),
        Line("L-3", "ACCT-2", "SKU-3", "Hose", 30_000),
        Line("L-R", "ACCT-2", "SKU-4", "Seal kit", 60_000, returned=True),
    ),
    examples=(),
)


def ts(n: int) -> str:
    """A deterministic timestamp n milliseconds after T0, valid ISO-8601 and lexically ordered."""
    s, ms = divmod(n, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"2026-01-01T{h:02d}:{m:02d}:{s:02d}.{ms:03d}Z"


def new_ledger(tmp: Path, seed: SeedData = SMALL, *, deadline: str = FAR, generation: int = 1) -> Ledger:
    tmp.mkdir(parents=True, exist_ok=True)
    led = Ledger.open(tmp / f"sbx_{generation}.db", create=True)
    led.create(sandbox_id="sbx-test", generation=generation, visitor_deadline=deadline, seed=seed, now=T0)
    return led


def proposal(n: int, line: str = "L-1", amount: int = 60_000, op: str = "credit", account: str = "ACCT-1") -> Proposal:
    return Proposal(f"req-{n}", f"R-{n:02d}", f"T-{n:04d}", op, account, line, amount)


def start_worker(led: Ledger, instance: str = "w-1") -> int:
    return led.record_worker_start(instance_id=instance, pid=os.getpid(), start_ticks=len(instance), now=T0)


def approve(led: Ledger, a: Action, now: str = T0, generation: int = 1) -> str:
    return led.approve(a.action_id, generation=generation, payload_digest=a.payload_digest, now=now).outcome
