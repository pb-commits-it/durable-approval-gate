"""The diagnostics a failed kill-test run records, on any system (the matrix that uses them runs on Linux)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from approval_gate.coordinator import Coordinator
from approval_gate.ledger import utc_now
from tests.fakes import InProcessSupervisor
from tests.killtest import diagnostics
from tests.killtest.receipts import SCHEMA, Receipt


def test_stderr_tails_keep_the_end_of_each_file(tmp_path: Path) -> None:
    (tmp_path / "w-1.stderr").write_bytes(b"x" * 100 + b"Traceback: the end\n")
    (tmp_path / "d-2.stderr").write_text("")
    (tmp_path / "unrelated.txt").write_text("not a worker")
    tails = {t["instance"]: t for t in diagnostics.stderr_tails(tmp_path, tail_bytes=19)}
    assert set(tails) == {"w-1", "d-2"}
    assert tails["w-1"] == {"instance": "w-1", "bytes": 119, "tail": "Traceback: the end\n"}
    assert tails["d-2"]["tail"] == ""
    assert diagnostics.stderr_tails(tmp_path / "absent") == []


async def test_collect_records_worker_runs_exits_approvals_and_stderr(tmp_path: Path) -> None:
    c = Coordinator(tmp_path / "state", supervisor=InProcessSupervisor())
    c.open()
    try:
        s, _ = await c.create_sandbox("visitor")
        await c.wait_closure(s.sandbox_id)
        await c.start_demo(s)
        await c.kill(s)
        with c.open_ledger(s.sandbox_id, 1) as led:
            a = led.actions(state="Waiting")[0]
            assert led.approve(a.action_id, generation=1, payload_digest=a.payload_digest, now=utc_now()).outcome == (
                "approved"
            )
        workers = tmp_path / "workers"
        workers.mkdir()
        (workers / "w-x.stderr").write_text('{"error": "open_failed"}\n')
        found = diagnostics.collect([c], workers)
    finally:
        await c.stop()

    [coordinator] = found["coordinators"]
    [sandbox] = coordinator["sandboxes"]
    assert sandbox["status"] == "open" and sandbox["lease"]["state"] == "active"
    [g1] = sandbox["generations"]
    runs = g1["worker_runs"]
    assert runs and all("exit_signal" in r and "exit_code" in r for r in runs)
    assert any(r["exit_signal"] == 9 for r in runs)  # the visitor's kill
    assert [x["action_id"] for x in g1["approved"]] == [a.action_id]  # held: no worker is running
    assert g1["receipts"]  # the seed's approvals settled earlier, each naming its worker run
    assert found["worker_stderr"][0]["tail"] == '{"error": "open_failed"}\n'
    assert json.loads(json.dumps(found)) == found  # it goes into the receipt as plain JSON


def test_a_failed_receipt_carries_diagnostics_and_keeps_its_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = Receipt(case="K2", title="t", expected="settled", state_dir=tmp_path)
    r.observe("diagnostics", coordinators=[], worker_stderr=[{"instance": "w-1", "bytes": 3, "tail": "x\n"}])
    monkeypatch.setenv("KILLTEST_RECEIPTS", str(tmp_path / "out"))
    path = r.write("fail", "AssertionError: timed out")
    assert path is not None
    body = json.loads(path.read_text())
    assert body["schema"] == SCHEMA == "approval-gate.killtest.v1"
    assert body["observations"][-1]["what"] == "diagnostics"
    assert body["observations"][-1]["worker_stderr"][0]["instance"] == "w-1"
