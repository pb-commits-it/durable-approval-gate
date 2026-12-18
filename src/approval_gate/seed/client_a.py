"""Client A's seed: a fictional parts distributor's support desk. Demo data only; nothing here is real.

The data is a fixed table, not random draws, so every sandbox starts from identical bytes. Its identity is the
generator name, the generator version and the SHA-256 of its canonical JSON (``SeedData.digest``), which the
generation's first event records.

The example proposals stand in for the agent's runs. No model produced them (no recording exists yet), so the
console labels them "Example proposals". They are loaded in this order; with action numbers starting at
``FIRST_ACTION_NUMBER`` they get the same identifiers as the console design (A-1033 to A-1043).

One deliberate hard case: after A-1039's return credit is approved by policy, the seed records that line
88-4762-4 was returned outside the gate (``external_returns``). The worker must then settle A-1039 as a
``DomainConflict`` with no ledger change (kill-test case R6). The approval-time check makes the later example
on line 88-4777-2 a refusal instead.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

FIRST_ACTION_NUMBER = 1033


@dataclass(frozen=True)
class Line:
    line_id: str
    account_id: str
    sku: str
    description: str
    invoiced_cents: int
    returned: bool = False


@dataclass(frozen=True)
class ExampleProposal:
    run_id: str
    step: int
    ticket_id: str
    operation: str
    account_id: str
    line_id: str
    amount_cents: int

    @property
    def client_request_id(self) -> str:
        return f"example:{self.run_id}:{self.step}"


@dataclass(frozen=True)
class SeedData:
    name: str
    generator_version: int
    accounts: tuple[tuple[str, str], ...]
    lines: tuple[Line, ...]
    examples: tuple[ExampleProposal, ...]
    external_returns: tuple[tuple[str, str], ...] = field(default=())
    """(line_id, after_run_id): mark the line returned outside the gate once that example has been proposed."""
    visitor_runs: tuple[ExampleProposal, ...] = field(default=())
    """Example runs a visitor can ask the agent's proposal from (``POST actions``); not loaded at creation."""

    def visitor_run(self, run_id: str, step: int) -> ExampleProposal | None:
        return next((r for r in self.visitor_runs if (r.run_id, r.step) == (run_id, step)), None)

    def canonical(self) -> bytes:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode()

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.canonical()).hexdigest()


def _acct(n: str) -> tuple[str, str]:
    return (f"ACCT-{n}", f"Synthetic customer {n}")


CLIENT_A = SeedData(
    name="client-a-support-desk",
    generator_version=1,
    accounts=(_acct("1186"), _acct("2290"), _acct("3317"), _acct("4471")),
    lines=(
        Line("88-4731-2", "ACCT-2290", "BRG-6204-2RS", "Deep-groove ball bearing 6204-2RS ×10", 12_630),
        Line("88-4740-1", "ACCT-1186", "CPL-JAW-L100", "Jaw coupling, L100 ×2", 31_800),
        Line("88-4748-3", "ACCT-4471", "GBX-WR-20", "Worm gear reducer, 20:1", 105_000),
        Line("88-4752-1", "ACCT-3317", "HSE-R2-12", "Hydraulic hose, R2 1/2 in, 25 ft", 15_050),
        Line("88-4755-4", "ACCT-2290", "PMP-GR-8", "Gear pump, 8 gpm", 26_000),
        Line("88-4760-2", "ACCT-1186", "MTR-TEFC-2", "Electric motor, TEFC 2 hp", 64_000),
        Line("88-4762-4", "ACCT-3317", "SEL-SH-200", "Shaft seal, 2 in", 21_400),
        Line("88-4770-F", "ACCT-2290", "FRT-LTL", "Freight, LTL", 8_640),
        Line("88-4783-1", "ACCT-1186", "GMT-1HP", "Gearmotor, 1 hp", 190_000),
        Line("88-4841-3", "ACCT-4471", "BRG-FLG-4B", "Flange bearing housing ×4", 124_000),
        Line("88-4857-1", "ACCT-3317", "CHN-60-10", "Roller chain #60, 10 ft ×5", 61_250),
        Line("88-4916-1", "ACCT-4471", "BRG-PB-CI", "Pillow-block bearing housing, cast iron ×2", 138_000),
        Line("88-4920-F", "ACCT-2290", "FRT-LTL", "Freight, LTL", 8_640),
        Line("88-4893-2", "ACCT-3317", "BLT-V-B", "V-belt, B-section ×12", 49_980),
        Line("88-4901-1", "ACCT-1186", "HSE-REEL-50", "Hydraulic hose reel, 50 ft", 50_000),
        Line("88-4777-2", "ACCT-4471", "SEL-KIT-CYL", "Seal kit, hydraulic cylinder", 21_400, returned=True),
    ),
    examples=(
        ExampleProposal("R-01", 1, "T-5470", "credit", "ACCT-2290", "88-4731-2", 4_210),
        ExampleProposal("R-02", 1, "T-5474", "return_credit", "ACCT-1186", "88-4740-1", 31_800),
        ExampleProposal("R-03", 1, "T-5479", "credit", "ACCT-4471", "88-4748-3", 105_000),
        ExampleProposal("R-04", 1, "T-5483", "credit", "ACCT-3317", "88-4752-1", 7_525),
        ExampleProposal("R-05", 1, "T-5490", "return_credit", "ACCT-2290", "88-4755-4", 26_000),
        ExampleProposal("R-06", 1, "T-5496", "credit", "ACCT-1186", "88-4760-2", 64_000),
        ExampleProposal("R-07", 1, "T-5502", "return_credit", "ACCT-3317", "88-4762-4", 21_400),
        ExampleProposal("R-08", 1, "T-5508", "credit", "ACCT-2290", "88-4770-F", 8_640),
        ExampleProposal("R-09", 1, "T-5511", "credit", "ACCT-1186", "88-4783-1", 190_000),
        ExampleProposal("R-10", 1, "T-5517", "credit", "ACCT-4471", "88-4841-3", 124_000),
        ExampleProposal("R-11", 1, "T-5519", "return_credit", "ACCT-3317", "88-4857-1", 61_250),
    ),
    external_returns=(("88-4762-4", "R-07"),),
    visitor_runs=(
        ExampleProposal("R-12", 1, "T-5521", "credit", "ACCT-4471", "88-4916-1", 138_000),
        ExampleProposal("R-13", 1, "T-5534", "credit", "ACCT-2290", "88-4920-F", 8_640),
        ExampleProposal("R-14", 1, "T-5540", "return_credit", "ACCT-3317", "88-4893-2", 49_980),
        ExampleProposal("R-15", 1, "T-5547", "return_credit", "ACCT-1186", "88-4901-1", 50_000),
        ExampleProposal("R-16", 1, "T-5552", "return_credit", "ACCT-4471", "88-4777-2", 21_400),
    ),
)
