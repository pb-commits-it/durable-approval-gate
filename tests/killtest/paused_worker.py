"""Test build of the worker: the production worker plus pause points. Never part of a release.

Environment:
- ``KILLTEST_PAUSE``: ``apply.before_begin``, ``apply.before_commit`` or ``apply.after_commit``; or
  ``KILLTEST_PAUSE_FILE``: a file holding that name, read when the worker starts (so one supervisor can start a
  paused worker, then an unpaused one);
- ``KILLTEST_DIR``: where ``<point>.reached`` is written when the worker reaches the pause point; it then blocks
  until it is killed (it never resumes on its own within the test's lifetime);
- ``KILLTEST_FAIL``: when set, the worker exits 75 (an operational failure) instead of settling; or
  ``KILLTEST_FAIL_FILE``: a file of lines; if any line occurs in this worker's ledger path, it exits 75;
- ``KILLTEST_FD_REPORT``: a path; before the handshake the worker writes its open descriptor numbers there;
- ``KILLTEST_STDERR_DIR``: when set, the worker's stderr goes to ``<dir>/<instance>.stderr`` (in production it is
  the service's journal), so a failed run's receipt can carry its tail;
- ``KILLTEST_STACKS_AFTER_S``: when set, a worker still running after that many seconds writes its stacks to
  stderr, and again at each interval after that (``faulthandler``), so a stuck worker shows where it is stuck.
"""

from __future__ import annotations

import faulthandler
import json
import os
import sys
import time
from pathlib import Path

from approval_gate import procinfo, worker
from approval_gate.ledger import utc_now


def write_atomically(path: Path, text: str) -> None:
    """Write to a sibling, then rename: a reader polling for ``path`` never sees it empty or half-written."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


class Pause:
    def __init__(self, point: str, where: Path) -> None:
        self.point = point
        self.where = where

    def _hold(self, point: str, action_id: str | None) -> None:
        if point != self.point:
            return
        log(event="pause_point_reached", point=point, action_id=action_id)
        write_atomically(self.where / f"{point}.reached", action_id or "")
        time.sleep(3600)  # held until the harness kills this process

    def before_begin(self) -> None:
        self._hold("apply.before_begin", None)

    def before_commit(self, action_id: str) -> None:
        self._hold("apply.before_commit", action_id)

    def after_commit(self, action_id: str) -> None:
        self._hold("apply.after_commit", action_id)


def log(**fields: object) -> None:
    print(json.dumps({"at": utc_now(), **fields}, sort_keys=True), file=sys.stderr, flush=True)


def diagnostics(args: list[str]) -> None:
    """Send stderr to this worker's own file and arm the stack dumps, as the environment asks."""
    directory = os.environ.get("KILLTEST_STDERR_DIR")
    if directory and "--instance" in args:
        Path(directory).mkdir(parents=True, exist_ok=True)
        path = Path(directory) / f"{args[args.index('--instance') + 1]}.stderr"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        if fd != 2:  # started with stderr closed, the file is already descriptor 2: keep it open
            os.dup2(fd, 2)
            os.close(fd)
    faulthandler.enable(file=sys.stderr)
    if after := os.environ.get("KILLTEST_STACKS_AFTER_S"):
        faulthandler.dump_traceback_later(float(after), repeat=True, file=sys.stderr)


def main() -> int:
    args = sys.argv[1:]
    diagnostics(args)
    report = os.environ.get("KILLTEST_FD_REPORT")
    if report:
        write_atomically(Path(report), " ".join(str(fd) for fd in procinfo.open_fds()))
    ledger = Path(args[args.index("--ledger") + 1])
    fail_file = os.environ.get("KILLTEST_FAIL_FILE")
    failing = (
        [ln for ln in Path(fail_file).read_text().splitlines() if ln] if fail_file and Path(fail_file).exists() else []
    )
    if os.environ.get("KILLTEST_FAIL") or any(s in str(ledger) for s in failing):
        log(event="failing_on_purpose", code=worker.EXIT_OPERATIONAL, ledger=ledger.name)
        sys.stdin.buffer.readline()
        return worker.EXIT_OPERATIONAL
    point = os.environ.get("KILLTEST_PAUSE")
    pause_file = os.environ.get("KILLTEST_PAUSE_FILE")
    if not point and pause_file and Path(pause_file).exists():
        point = Path(pause_file).read_text().strip() or None
    hooks = Pause(point, Path(os.environ["KILLTEST_DIR"])) if point else None
    instance = args[args.index("--instance") + 1]
    mode = args[args.index("--mode") + 1]
    log(event="started", pid=os.getpid(), instance=instance, mode=mode, pause=point, ledger=ledger.name)
    code = worker.run(ledger, instance=instance, mode=mode, stdin=sys.stdin.buffer, hooks=hooks)
    log(event="exiting", code=code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
