"""Settlement under a real SIGKILL, with plain worker processes started by this test (not by the supervisor).

These run on any POSIX system, including macOS. They exercise the transaction boundary of settlement on the
local filesystem. They are development evidence only: they write no ``approval-gate.killtest.v1`` receipt, and
the Linux CI matrix in tests/killtest is the only source of kill-test results.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from approval_gate import procinfo
from approval_gate.ledger import Ledger, utc_now
from tests.helpers import T0, approve, new_ledger, proposal

ROOT = Path(__file__).resolve().parents[2]


def start(
    led: Ledger, path: Path, instance: str, *, pause: str | None, where: Path
) -> tuple[subprocess.Popen[bytes], int]:
    """Start a worker process, record its run (pid and start ticks where the system has them), then hand it the id."""
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(ROOT), "KILLTEST_DIR": str(where)}
    if pause:
        env["KILLTEST_PAUSE"] = pause
    p = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "tests.killtest.paused_worker",
            "--ledger",
            str(path),
            "--instance",
            instance,
            "--mode",
            "demo",
        ],
        stdin=subprocess.PIPE,
        env=env,
        close_fds=True,
    )
    ticks = procinfo.start_ticks(p.pid) if Path("/proc").is_dir() else -1  # -1: not available on this system
    run_id = led.record_worker_start(instance_id=instance, pid=p.pid, start_ticks=ticks, now=utc_now())
    assert p.stdin is not None
    p.stdin.write(f"{run_id}\n".encode())
    p.stdin.flush()
    return p, run_id


def wait_for(marker: Path, p: subprocess.Popen[bytes], seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while not marker.exists():
        assert p.poll() is None, f"worker exited early with {p.returncode}"
        assert time.monotonic() < deadline, f"{marker.name} not reached"
        time.sleep(0.02)


def kill(p: subprocess.Popen[bytes], led: Ledger, run_id: int) -> None:
    os.kill(p.pid, signal.SIGKILL)  # the test harness's own child; the service itself never signals by pid
    assert p.wait(timeout=10) == -signal.SIGKILL
    led.record_worker_exit(run_id, exit_signal=9, exit_code=None, now=utc_now(), why="killed by the test")


def settle_with_a_fresh_worker(led: Ledger, path: Path, where: Path) -> None:
    p, run_id = start(led, path, "w-after", pause=None, where=where)
    deadline = time.monotonic() + 20
    while led.approved_count() > 0:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert p.stdin is not None
    p.stdin.close()
    assert p.wait(timeout=10) == 0
    led.record_worker_exit(run_id, exit_signal=None, exit_code=0, now=utc_now(), why="done")


@pytest.mark.parametrize("point", ["apply.before_begin", "apply.before_commit", "apply.after_commit"])
def test_local_sigkill_at_each_pause_point_settles_exactly_once(tmp_path: Path, point: str) -> None:
    led = new_ledger(tmp_path)
    path = tmp_path / "sbx_1.db"
    a, _ = led.propose(proposal(1, amount=60_000), now=T0)
    assert approve(led, a) == "approved"
    entries_before = led.totals()["ledger_entries"]
    p, run_id = start(led, path, "w-killed", pause=point, where=tmp_path)
    wait_for(tmp_path / f"{point}.reached", p)
    kill(p, led, run_id)

    after_kill = led.action(a.action_id)
    assert after_kill is not None
    if point == "apply.after_commit":
        assert after_kill.state == "Applied"  # the commit landed before the kill: the whole settlement is there
        assert led.totals()["ledger_entries"] == entries_before + 1
    else:
        assert after_kill.state == "Approved"  # nothing partial: no receipt, no entry, reservation still live
        assert led.totals()["ledger_entries"] == entries_before
        assert led.totals()["receipts"] == {"applied": 0, "rejected_domain_conflict": 0}
    assert led.invariants(acknowledged=[a.action_id]) == []

    settle_with_a_fresh_worker(led, path, tmp_path)
    assert led.action(a.action_id).state == "Applied"  # type: ignore[union-attr]
    assert led.totals()["ledger_entries"] == entries_before + 1
    assert led.invariants(drained=True, acknowledged=[a.action_id]) == []
    exited = led.conn.execute("SELECT exit_signal FROM worker_run WHERE worker_instance_id = 'w-killed'").fetchone()
    assert exited[0] == 9
