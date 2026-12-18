"""Recompute the proof page's numbers from ``approval-gate.killtest.v1`` receipts, keeping failed runs (D10).

**The canonical source is the kill-test job of a ``push`` run on ``main``, on ext4.** Only those receipts count
toward the page's numbers, failed ones included. On a push to ``main`` the receipt's ``environment.commit`` is the
``main`` commit the matrix ran on, a permanent part of the repository's history. On a ``pull_request`` run it is
GitHub's temporary merge preview (``refs/pull/<n>/merge``), which never becomes part of that history, so those
receipts, along with local runs and receipts that record no event, are listed apart with the reason and never
counted. Every counted case lists the ``main`` commits its runs came from.

A receipt that doesn't hold together (a missing or wrongly typed field, an unknown case, a pass that records
invariant violations, a failure with no reason, a CI link that isn't a GitHub Actions run, a ``head_commit`` that
isn't a full 40-hex SHA, or one that differs from ``commit`` on a push run, a run id that another file also claims)
is invalid: the tool lists it and exits 1, so a broken, edited or copied receipt can never quietly change a number.
``head_commit`` is optional (ADR 0016): receipts written before it existed stay valid. With no counted receipts the
page's status is "to be measured".

Usage: ``python -m tools.proof <receipts directory> <output summary.json>``
"""

from __future__ import annotations

import json
import re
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
SHA = re.compile(r"[0-9a-f]{40}")
MAIN = "refs/heads/main"
COUNTED_FROM = "push runs on main"
CI_RUN = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/\d+")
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


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _optional_str(value: Any) -> bool:
    return value is None or isinstance(value, str)


def problems_with(r: Any) -> list[str]:
    if not isinstance(r, dict):
        return ["not a JSON object"]
    out = [f"missing {k}" for k in REQUIRED if k not in r]
    if out:
        return out
    for key in ("schema", "case", "run_id", "started_at", "finished_at", "expected", "outcome"):
        if not isinstance(r[key], str) or not r[key]:
            out.append(f"{key} is not a non-empty string")
    for key in ("acknowledged", "invariant_violations"):
        if not _strings(r[key]):
            out.append(f"{key} is not a list of strings")
    if not isinstance(r["observations"], list):
        out.append("observations is not a list")
    if not _optional_str(r.get("error")):
        out.append("error is not a string")
    env = r["environment"]
    if not isinstance(env, dict) or not isinstance(env.get("ci"), dict) or not isinstance(env.get("runtime"), dict):
        out.append("environment without ci and runtime")
    else:
        for key in ("kernel", "filesystem", "commit"):
            if not _optional_str(env.get(key)):
                out.append(f"environment.{key} is not a string")
        if "head_commit" in env and not (isinstance(env["head_commit"], str) and SHA.fullmatch(env["head_commit"])):
            out.append("environment.head_commit is not a 40-hex commit SHA")
        for key in ("event", "ref"):
            if not _optional_str(env["ci"].get(key)):
                out.append(f"environment.ci.{key} is not a string")
        for key in ("sqlite_version", "python"):
            if not _optional_str(env["runtime"].get(key)):
                out.append(f"environment.runtime.{key} is not a string")
        url = env["ci"].get("url")
        if url is not None and not (isinstance(url, str) and CI_RUN.fullmatch(url)):
            out.append("environment.ci.url is not a GitHub Actions run")
    if out:
        return out  # the checks below need the types above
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
    if r["outcome"] == "fail" and not r.get("error") and not r["invariant_violations"]:
        out.append("a failure with no error and no invariant violation")
    env = r["environment"]
    if env["ci"].get("event") == "push" and "head_commit" in env and env["head_commit"] != env.get("commit"):
        out.append("a push run whose head_commit differs from its commit")
    return out


def not_counted(r: dict[str, Any]) -> str | None:
    """None when the receipt counts (a CI push run on main, on ext4); otherwise why it doesn't."""
    env = r["environment"]
    ci = env["ci"]
    if not ci.get("url"):
        return str(ci.get("reason") or "not a CI run")
    if env.get("filesystem") != "ext4":
        return f"filesystem {env.get('filesystem')!r}, not ext4"
    if not ci.get("event"):
        return f"no CI event recorded; only {COUNTED_FROM} count"
    if ci["event"] != "push":
        return f"a {ci['event']} run, whose commit is not on main; only {COUNTED_FROM} count"
    if ci.get("ref") != MAIN:
        return f"a push to {ci.get('ref')!r}; only {COUNTED_FROM} count"
    if not (isinstance(env.get("commit"), str) and SHA.fullmatch(env["commit"])):
        return "a push run on main without a full commit SHA"
    return None


def load(directory: Path) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    good: list[dict[str, Any]] = []
    bad: list[dict[str, str]] = []
    for path in sorted(directory.glob("*.json")) if directory.exists() else []:
        try:
            r = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            bad.append({"file": path.name, "problem": f"unreadable: {exc}"})
            continue
        found = problems_with(r)
        if found:
            bad.append({"file": path.name, "problem": "; ".join(found)})
        else:
            good.append({**r, "_file": path.name})
    # A run id claimed by two files is a copy: neither counts.
    claims = Counter(r["run_id"] for r in good)
    for r in [r for r in good if claims[r["run_id"]] > 1]:
        bad.append({"file": r["_file"], "problem": f"run_id {r['run_id']!r} is also claimed by another file"})
    good = [{k: v for k, v in r.items() if k != "_file"} for r in good if claims[r["run_id"]] == 1]
    return good, sorted(bad, key=lambda b: b["file"])


def summarize(receipts: list[dict[str, Any]], invalid: list[dict[str, str]]) -> dict[str, Any]:
    ci = [r for r in receipts if not_counted(r) is None]
    other = [r for r in receipts if not_counted(r) is not None]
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
                "commits": sorted({r["environment"]["commit"] for r in runs}),
                "failures": [
                    {
                        "run_id": r["run_id"],
                        "finished_at": r["finished_at"],
                        "ci_url": r["environment"]["ci"]["url"],
                        "error": (r.get("error") or "")[:500],
                        "invariant_violations": len(r["invariant_violations"]),
                        "violations": r["invariant_violations"],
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
        "counted_from": COUNTED_FROM,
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
                "reason": not_counted(r),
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
    print(
        f"PASS: {summary['receipts']['ci']} counted receipt(s) from {COUNTED_FROM}, "
        f"{summary['receipts']['not_ci']} not counted, status {summary['status']!r}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
