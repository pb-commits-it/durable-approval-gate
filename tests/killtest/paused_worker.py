"""Test build of the worker: the production worker plus pause points. Never part of a release.

Environment:
- ``KILLTEST_PAUSE``: ``apply.before_begin``, ``apply.before_commit`` or ``apply.after_commit``; or
  ``KILLTEST_PAUSE_FILE``: a file holding that name, read when the worker starts (so one supervisor can start a
  paused worker, then an unpaused one);
- ``KILLTEST_DIR``: where ``<point>.reached`` is written when the worker reaches the pause point; it then blocks
  until it is killed (it never resumes on its own within the test's lifetime);
- ``KILLTEST_FAIL``: when set, the worker exits 75 (an operational failure) instead of settling; or
  ``KILLTEST_FAIL_FILE``: a file of lines; if any line occurs in this worker's ledger path, it exits 75;
- ``KILLTEST_FD_REPORT``: a path; before the handshake the worker writes its open descriptor numbers there.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from approval_gate import procinfo, worker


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
        write_atomically(self.where / f"{point}.reached", action_id or "")
        time.sleep(3600)  # held until the harness kills this process

    def before_begin(self) -> None:
        self._hold("apply.before_begin", None)

    def before_commit(self, action_id: str) -> None:
        self._hold("apply.before_commit", action_id)

    def after_commit(self, action_id: str) -> None:
        self._hold("apply.after_commit", action_id)


def main() -> int:
    report = os.environ.get("KILLTEST_FD_REPORT")
    if report:
        write_atomically(Path(report), " ".join(str(fd) for fd in procinfo.open_fds()))
    args = sys.argv[1:]
    ledger = Path(args[args.index("--ledger") + 1])
    fail_file = os.environ.get("KILLTEST_FAIL_FILE")
    failing = (
        [ln for ln in Path(fail_file).read_text().splitlines() if ln] if fail_file and Path(fail_file).exists() else []
    )
    if os.environ.get("KILLTEST_FAIL") or any(s in str(ledger) for s in failing):
        sys.stdin.buffer.readline()
        return worker.EXIT_OPERATIONAL
    point = os.environ.get("KILLTEST_PAUSE")
    pause_file = os.environ.get("KILLTEST_PAUSE_FILE")
    if not point and pause_file and Path(pause_file).exists():
        point = Path(pause_file).read_text().strip() or None
    hooks = Pause(point, Path(os.environ["KILLTEST_DIR"])) if point else None
    instance = args[args.index("--instance") + 1]
    mode = args[args.index("--mode") + 1]
    return worker.run(ledger, instance=instance, mode=mode, stdin=sys.stdin.buffer, hooks=hooks)


if __name__ == "__main__":
    raise SystemExit(main())
