"""The test build of the worker writes its stderr to its own file when the matrix asks, on any POSIX system.

In production a worker's stderr is the service's journal; only the kill-test matrix redirects it, so that a failed
run's receipt can carry each worker's last words.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from tests.helpers import T0, approve, new_ledger, proposal

ROOT = Path(__file__).resolve().parents[2]


def run_worker(
    tmp_path: Path, ledger: Path, instance: str, extra: dict[str, str], stdin: bytes | None
) -> subprocess.Popen[bytes]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(ROOT),
        "KILLTEST_DIR": str(tmp_path),
        "KILLTEST_STDERR_DIR": str(tmp_path / "workers"),
        **extra,
    }
    argv = [sys.executable, "-m", "tests.killtest.paused_worker", "--ledger", str(ledger)]
    p = subprocess.Popen(
        [*argv, "--instance", instance, "--mode", "demo"],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        close_fds=True,
    )
    if stdin is not None:
        assert p.stdin is not None
        p.stdin.write(stdin)
        p.stdin.flush()
    return p


def test_an_operational_exit_leaves_its_reason_in_the_worker_file(tmp_path: Path) -> None:
    p = run_worker(tmp_path, tmp_path / "missing.db", "w-gone", {}, b"7\n")
    assert p.wait(timeout=30) == 75
    assert p.stderr is not None and p.stderr.read() == b""  # nothing went to the inherited stream
    text = (tmp_path / "workers" / "w-gone.stderr").read_text()
    assert '"event": "started"' in text and '"error": "open_failed"' in text and '"code": 75' in text


def test_a_stuck_worker_dumps_its_stack_to_its_file(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)
    a, _ = led.propose(proposal(1), now=T0)
    assert approve(led, a) == "approved"
    run_id = led.record_worker_start(instance_id="w-held", pid=1, start_ticks=1, now=T0)
    extra = {"KILLTEST_PAUSE": "apply.before_begin", "KILLTEST_STACKS_AFTER_S": "0.2"}
    p = run_worker(tmp_path, tmp_path / "sbx_1.db", "w-held", extra, f"{run_id}\n".encode())
    path = tmp_path / "workers" / "w-held.stderr"
    try:
        deadline = time.monotonic() + 20
        while "_hold" not in (path.read_text() if path.exists() else ""):
            assert p.poll() is None, f"worker exited with {p.returncode}"
            assert time.monotonic() < deadline, "no stack dump"
            time.sleep(0.05)
    finally:
        p.kill()  # this test's own child; the service itself never signals by pid
        p.wait(timeout=10)
    text = path.read_text()
    assert '"event": "pause_point_reached"' in text and "paused_worker.py" in text


def test_the_redirect_keeps_stderr_when_the_file_opens_as_descriptor_2(tmp_path: Path) -> None:
    """Started with stderr closed, the worker's file opens as descriptor 2; the redirect must not close it again."""
    code = (
        "import os, sys\n"
        "os.close(2)\n"
        "from tests.killtest import paused_worker\n"
        "paused_worker.diagnostics(['--instance', 'w-fd2'])\n"
        "paused_worker.log(event='still_writing')\n"
    )
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(ROOT), "KILLTEST_STDERR_DIR": str(tmp_path)}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=60)
    assert done.returncode == 0
    assert '"event": "still_writing"' in (tmp_path / "w-fd2.stderr").read_text()
