"""The proof page's numbers are recomputed from receipts; failed runs stay; nothing counts that isn't from CI."""

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from tools import proof

ROOT = Path(__file__).resolve().parents[2]

CI_URL = "https://github.com/example/durable-approval-gate/actions/runs/1"


def receipt(case: str = "K1", outcome: str = "pass", ci: bool = True, **extra: Any) -> dict[str, Any]:
    r: dict[str, Any] = {
        "schema": proof.SCHEMA,
        "case": case,
        "title": proof.CASES[case][0] if case in proof.CASES else "x",
        "run_id": f"run-{case}-{outcome}-{ci}",
        "started_at": "2026-01-01T00:00:00.000Z",
        "finished_at": "2026-01-01T00:00:01.000Z",
        "expected": proof.CASES[case][1] if case in proof.CASES else "settled",
        "outcome": outcome,
        "error": None if outcome == "pass" else "AssertionError: example",
        "environment": {
            "runtime": {"python": "3.12.12", "sqlite_version": "3.50.4"},
            "kernel": "6.8.0",
            "filesystem": "ext4",
            "ci": {"url": CI_URL} if ci else {"url": None, "reason": "not a CI run"},
        },
        "acknowledged": ["A-1035"],
        "invariant_violations": [] if outcome == "pass" else ["balance differs from its ledger sum: ACCT-1"],
        "observations": [],
    }
    r.update(extra)
    return r


def write(tmp_path: Path, receipts: list[Any]) -> Path:
    d = tmp_path / "receipts"
    d.mkdir()
    for i, r in enumerate(receipts):
        (d / f"{i}.json").write_text(json.dumps(r) if not isinstance(r, str) else r)
    return d


def test_no_receipts_means_to_be_measured(tmp_path: Path) -> None:
    out = tmp_path / "summary.json"
    assert proof.main([str(tmp_path / "none"), str(out)]) == 0
    s = json.loads(out.read_text())
    assert s["status"] == "to be measured" and s["totals"]["runs"] == 0
    assert {c["status"] for c in s["cases"]} == {"to be measured"} and len(s["cases"]) == len(proof.CASES)
    text = out.read_text().lower()
    assert "measured in" not in text and "verified" not in text and "live" not in text


def test_failed_runs_are_kept_and_counted(tmp_path: Path) -> None:
    d = write(tmp_path, [receipt("K1"), receipt("K1", "fail"), receipt("N1")])
    s = proof.summarize(*proof.load(d))
    k1 = next(c for c in s["cases"] if c["case"] == "K1")
    assert (k1["runs"], k1["passed"], k1["failed"], k1["status"]) == (2, 1, 1, "failing")
    assert k1["failures"][0]["invariant_violations"] == 1  # a count, as the proof screen reads it
    assert k1["failures"][0]["violations"] == ["balance differs from its ledger sum: ACCT-1"]
    assert s["totals"] == {"runs": 3, "passed": 2, "failed": 1, "acknowledged_approvals": 3, "invariant_violations": 1}
    assert s["status"] == "from CI receipts"


def test_receipts_not_from_ci_never_count(tmp_path: Path) -> None:
    d = write(tmp_path, [receipt("K1", ci=False)])
    s = proof.summarize(*proof.load(d))
    assert s["status"] == "to be measured" and s["totals"]["runs"] == 0
    assert s["not_ci"] == [{"case": "K1", "run_id": "run-K1-pass-False", "outcome": "pass", "reason": "not a CI run"}]


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        {"schema": proof.SCHEMA},
        receipt("K9"),
        receipt("K1", expected="refused"),
        receipt("K1", invariant_violations=["x"]),
        receipt("K1", error="Traceback"),
        receipt("K1", outcome="skipped"),
        receipt("K1", schema="other.v1"),
        {**receipt("K1"), "case": []},
        receipt("K1", acknowledged="A-1035"),
        receipt("K1", "fail", invariant_violations="x"),
        receipt("K1", finished_at=5),
        receipt("K1", environment={"runtime": {}, "kernel": ["6.8"], "filesystem": "ext4", "ci": {"url": None}}),
        receipt("K1", environment={"runtime": {}, "filesystem": "ext4", "ci": {"url": "javascript:alert(1)"}}),
        receipt("K1", environment={"runtime": {}, "filesystem": "ext4", "ci": {"url": "/actions/runs/1"}}),
        receipt("K1", environment={"runtime": {}, "filesystem": "ext4", "ci": {"url": CI_URL + "\n"}}),
        receipt("K1", "fail", error=None, invariant_violations=[]),
    ],
)
def test_an_invalid_receipt_fails_the_build(tmp_path: Path, bad: Any) -> None:
    d = write(tmp_path, [receipt("K1"), bad])
    out = tmp_path / "summary.json"
    assert proof.main([str(d), str(out)]) == 1
    s = json.loads(out.read_text())
    assert s["receipts"]["invalid"] == 1 and s["totals"]["runs"] == 1


def test_a_receipt_that_is_not_utf8_is_reported_by_name(tmp_path: Path) -> None:
    d = write(tmp_path, [receipt("K1")])
    (d / "latin1.json").write_bytes(b'{"case": "K1", "title": "caf\xe9"}')
    out = tmp_path / "summary.json"
    assert proof.main([str(d), str(out)]) == 1
    s = json.loads(out.read_text())
    assert s["receipts"]["invalid"] == 1 and s["totals"]["runs"] == 1
    assert s["invalid"][0]["file"] == "latin1.json" and s["invalid"][0]["problem"].startswith("unreadable: ")


def test_every_matrix_case_is_on_the_proof_page() -> None:
    """The kill-test matrix's markers and the proof page's case list are the same set, with the same expectations."""
    tree = ast.parse((ROOT / "tests/killtest/test_matrix.py").read_text())
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "killtest":
            kw = {k.arg: ast.literal_eval(k.value) for k in node.keywords}
            cases = ["K2", "K3", "K4"] if kw["case"] == "K2-K4" else [kw["case"]]
            for case in cases:
                found[case] = kw["expected"]
    assert found == {case: expected for case, (_, expected) in proof.CASES.items()}


def test_a_copied_receipt_counts_for_nothing(tmp_path: Path) -> None:
    d = write(tmp_path, [receipt("K1"), receipt("K1"), receipt("N1")])
    out = tmp_path / "summary.json"
    assert proof.main([str(d), str(out)]) == 1
    s = json.loads(out.read_text())
    assert s["receipts"]["invalid"] == 2 and s["totals"]["runs"] == 1  # both copies out; N1 still counts


def test_a_ci_receipt_not_on_ext4_is_not_from_ci(tmp_path: Path) -> None:
    r = receipt("K1")
    r["environment"]["filesystem"] = "tmpfs"
    s = proof.summarize(*proof.load(write(tmp_path, [r])))
    assert s["status"] == "to be measured" and s["totals"]["runs"] == 0
    assert s["not_ci"][0]["reason"] == "filesystem 'tmpfs', not ext4"
