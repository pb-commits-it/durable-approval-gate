"""Recompute the proof page's numbers from ``approval-gate.killtest.v1`` receipts, keeping failed runs (D10).

Only receipts from a CI run (``environment.ci.url`` set) count toward the page's numbers; others are listed apart,
labelled "not from CI". A receipt that doesn't hold together (missing fields, an unknown case, a pass that
records invariant violations) is invalid: the tool lists it and exits 1, so a broken or edited receipt can never
quietly change a number. With no CI receipts the page's status is "to be measured".

Usage: ``python -m tools.proof <receipts directory> <output summary.json>``
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCHEMA = "approval-gate.killtest.v1"
SUMMARY = "approval-gate.proof.v1"
CASES: dict[str, tuple[str, str]] = {
    "K1": ("Kill during Waiting", "settled"),
    "K2": ("Kill after the approval commit, before settlement begins", "settled"),
    "K3": ("Kill at apply.before_commit", "settled"),
    "K4": ("Kill at apply.after_commit, before the response", "settled"),
    "K5": ("Full coordinator restart on the same database and generation", "settled"),
    "R1": ("Two workers apply the same approvals", "settled"),
    "R2": ("Double-click approve", "settled"),
    "R3": ("Approve against reset on the old generation", "settled"),
    "R4": ("Duplicate return reservation", "refused"),
    "R5": ("Credit over refundable capacity, refused at approval", "refused"),
    "R6": ("A pre-existing conflict settles as DomainConflict", "settled"),
    "R7": ("Worker killed, visitor gone past expiry, closed and drained", "settled"),
    "N1": ("Kill with no running process", "incomplete"),
    "N2": ("Exit not observed", "incomplete"),
    "N3": ("pidfd unavailable: refused, no PID fallback", "refused"),
    "N4": ("Lease expired mid-demo", "incomplete"),
    "L1": ("Children and descriptors across kills and restarts", "settled"),
    "L2": ("Workers inherit no SQLite descriptors", "settled"),
    "L3": ("Recovery slots stay available while demo slots are full", "settled"),
    "L4": ("One wedged sandbox while another completes", "settled"),
    "L5": ("Long reader, then a completed post-drain TRUNCATE", "settled"),
}
REQUIRED = (
    "schema",
    "case",
    "run_id",
    "started_at",
    "finished_at",
    "expected",
    "outcome",
    "environment",
    "acknowledged",
    "invariant_violations",
    "observations",
)


def problems_with(r: Any) -> list[str]:
    if not isinstance(r, dict):
        return ["not a JSON object"]
    out = [f"missing {k}" for k in REQUIRED if k not in r]
    if out:
        return out
    if r["schema"] != SCHEMA:
        out.append(f"schema {r['schema']!r}")
    if r["case"] not in CASES:
        out.append(f"unknown case {r['case']!r}")
    elif r["expected"] != CASES[r["case"]][1]:
        out.append(f"expected {r['expected']!r} differs from the case's {CASES[r['case']][1]!r}")
    if r["outcome"] not in ("pass", "fail"):
        out.append(f"outcome {r['outcome']!r}")
    if r["outcome"] == "pass" and r["invariant_violations"]:
        out.append("a pass that records invariant violations")
    if r["outcome"] == "pass" and r.get("error"):
        out.append("a pass that records an error")
    env = r["environment"]
    if not isinstance(env, dict) or not isinstance(env.get("ci"), dict) or not isinstance(env.get("runtime"), dict):
        out.append("environment without ci and runtime")
    return out


def load(directory: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    good: list[dict[str, Any]] = []
    bad: list[dict[str, str]] = []
    for path in sorted(directory.glob("*.json")) if directory.exists() else []:
        try:
            r = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            bad.append({"file": path.name, "problem": f"unreadable: {exc}"})
            continue
        found = problems_with(r)
        if found:
            bad.append({"file": path.name, "problem": "; ".join(found)})
        else:
            good.append(r)
    return good, bad


def summarize(receipts: list[dict[str, Any]], invalid: list[dict[str, str]]) -> dict[str, Any]:
    ci = [r for r in receipts if r["environment"]["ci"].get("url")]
    other = [r for r in receipts if not r["environment"]["ci"].get("url")]
    cases = []
    for case, (title, expected) in CASES.items():
        runs = sorted((r for r in ci if r["case"] == case), key=lambda r: r["finished_at"])
        failed = [r for r in runs if r["outcome"] == "fail"]
        cases.append(
            {
                "case": case,
                "title": title,
                "expected": expected,
                "runs": len(runs),
                "passed": len(runs) - len(failed),
                "failed": len(failed),
                "status": "to be measured" if not runs else ("failing" if failed else "passing in CI"),
                "last_run_at": runs[-1]["finished_at"] if runs else None,
                "ci_runs": sorted({r["environment"]["ci"]["url"] for r in runs}),
                "failures": [
                    {
                        "run_id": r["run_id"],
                        "finished_at": r["finished_at"],
                        "ci_url": r["environment"]["ci"]["url"],
                        "error": (r.get("error") or "")[:500],
                        "invariant_violations": r["invariant_violations"],
                    }
                    for r in failed
                ],
            }
        )
    envs = Counter(
        (
            r["environment"].get("kernel"),
            r["environment"].get("filesystem"),
            r["environment"]["runtime"].get("sqlite_version"),
            r["environment"]["runtime"].get("python"),
        )
        for r in ci
    )
    return {
        "schema": SUMMARY,
        "status": "to be measured" if not ci else "from CI receipts",
        "receipts": {"ci": len(ci), "not_ci": len(other), "invalid": len(invalid)},
        "totals": {
            "runs": len(ci),
            "passed": sum(1 for r in ci if r["outcome"] == "pass"),
            "failed": sum(1 for r in ci if r["outcome"] == "fail"),
            "acknowledged_approvals": sum(len(r["acknowledged"]) for r in ci),
            "invariant_violations": sum(len(r["invariant_violations"]) for r in ci),
        },
        "cases": cases,
        "environments": [
            {"kernel": k, "filesystem": f, "sqlite": s, "python": p, "runs": n}
            for (k, f, s, p), n in sorted(envs.items(), key=lambda kv: str(kv[0]))
        ],
        "not_ci": [
            {
                "case": r["case"],
                "run_id": r["run_id"],
                "outcome": r["outcome"],
                "reason": r["environment"]["ci"].get("reason"),
            }
            for r in other
        ],
        "invalid": invalid,
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m tools.proof <receipts directory> <output summary.json>")
        return 1
    receipts, invalid = load(Path(args[0]))
    summary = summarize(receipts, invalid)
    out = Path(args[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for item in invalid:
        print(f"FAIL: invalid receipt {item['file']}: {item['problem']}")
    if invalid:
        return 1
    print(f"PASS: {summary['receipts']['ci']} CI receipt(s), status {summary['status']!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
