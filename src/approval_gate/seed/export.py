"""Write the static first view, ``seed/v1/initial.json``: the queue before any sandbox exists (D7, N-01).

nginx serves it outside ``auth_request``; reading it creates nothing. It holds only the synthetic seed: accounts,
order lines and the example proposals with what policy v1 would do with each. Nothing in it has run.

Usage: ``python -m approval_gate.seed.export <output path>``
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .. import config
from .client_a import CLIENT_A, FIRST_ACTION_NUMBER, SeedData


def initial_view(seed: SeedData = CLIENT_A) -> dict[str, Any]:
    return {
        "schema": "approval-gate.seed-view.v1",
        "labels": ["Demo · fictional client", "Synthetic data", "Example proposals"],
        "note": "The queue before a sandbox exists. Nothing here has been approved, applied or run.",
        "seed": {"name": seed.name, "generator_version": seed.generator_version, "sha256": seed.digest},
        "policy": {"version": config.POLICY_VERSION, "threshold_cents": config.THRESHOLD_CENTS},
        "accounts": [{"account_id": a, "name": n} for a, n in seed.accounts],
        "order_lines": [
            {
                "line_id": ln.line_id,
                "account_id": ln.account_id,
                "description": ln.description,
                "invoiced_cents": ln.invoiced_cents,
                "returned": ln.returned,
            }
            for ln in seed.lines
        ],
        "example_proposals": [
            {
                "action_id": f"A-{FIRST_ACTION_NUMBER + i}",
                "run_id": e.run_id,
                "ticket_id": e.ticket_id,
                "operation": e.operation,
                "account_id": e.account_id,
                "line_id": e.line_id,
                "amount_cents": e.amount_cents,
                "needs_person": e.amount_cents >= config.THRESHOLD_CENTS,
            }
            for i, e in enumerate(seed.examples)
        ],
        "visitor_runs": [
            {
                "run_id": r.run_id,
                "step": r.step,
                "ticket_id": r.ticket_id,
                "operation": r.operation,
                "account_id": r.account_id,
                "line_id": r.line_id,
                "amount_cents": r.amount_cents,
            }
            for r in seed.visitor_runs
        ],
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m approval_gate.seed.export <output path>")
        return 1
    out = Path(args[0])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(initial_view(), indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    print(f"PASS: wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
