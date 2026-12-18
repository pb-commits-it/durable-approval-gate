import os
from pathlib import Path
from typing import BinaryIO

from approval_gate import worker
from tests.helpers import T0, approve, new_ledger, proposal, start_worker


def pipe_with(data: bytes) -> BinaryIO:
    """A real pipe (the worker selects on its descriptor) holding ``data`` and then end of input."""
    r, w = os.pipe()
    os.write(w, data)
    os.close(w)
    return os.fdopen(r, "rb")


def test_no_start_line_means_no_work(tmp_path: Path) -> None:
    assert worker.run(tmp_path / "x.db", instance="w", mode="drain", stdin=pipe_with(b"")) == worker.EXIT_NO_START


def test_drain_settles_everything_then_exits_zero(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    ids = []
    for i in range(3):
        a, _ = led.propose(proposal(i, line="L-1", amount=20_000), now=T0)
        ids.append(a.action_id)
    run_id = start_worker(led)
    code = worker.run(tmp_path / "sbx_1.db", instance="d", mode="drain", stdin=pipe_with(f"{run_id}\n".encode()))
    assert code == worker.EXIT_DONE
    assert led.invariants(drained=True, acknowledged=ids) == []
    assert led.totals()["receipts"]["applied"] == 3


def test_demo_worker_exits_when_the_coordinator_goes_away(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    a, _ = led.propose(proposal(1), now=T0)
    approve(led, a)
    run_id = start_worker(led)
    stdin = pipe_with(f"{run_id}\nwake\n".encode())  # then end of input
    assert worker.run(tmp_path / "sbx_1.db", instance="w", mode="demo", stdin=stdin, poll_ms=10) == worker.EXIT_DONE
    assert led.action(a.action_id).state == "Applied"  # type: ignore[union-attr]


def test_an_operational_failure_exits_75_and_writes_no_conflict(tmp_path: Path) -> None:
    code = worker.run(tmp_path / "missing.db", instance="d", mode="drain", stdin=pipe_with(b"1\n"))
    assert code == worker.EXIT_OPERATIONAL
    assert not (tmp_path / "missing.db").exists()


def test_an_exited_run_id_is_operational_not_a_receipt(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    a, _ = led.propose(proposal(1), now=T0)
    approve(led, a)
    run_id = start_worker(led)
    led.record_worker_exit(run_id, exit_signal=9, exit_code=None, now=T0, why="test")
    code = worker.run(tmp_path / "sbx_1.db", instance="w", mode="drain", stdin=pipe_with(f"{run_id}\n".encode()))
    assert code == worker.EXIT_OPERATIONAL
    assert led.totals()["receipts"] == {"applied": 0, "rejected_domain_conflict": 0}


def test_lines_split_across_writes_and_a_timeout() -> None:
    r, w = os.pipe()
    lines = worker.LineInput(r)
    os.write(w, b"12")
    assert lines.readline(0.05) is None  # no full line yet
    os.write(w, b"3\nwake\nwa")
    assert lines.readline(0.05) == b"123\n" and lines.readline(0.05) == b"wake\n"
    os.close(w)
    assert lines.readline(0.05) == b"wa" and lines.readline(0.05) == b""
    os.close(r)
