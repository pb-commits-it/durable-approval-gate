"""Process facts the supervisor records as evidence. They are never authority to signal anything (D5)."""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path


class PidfdUnavailable(RuntimeError):
    """The kernel or interpreter lacks pidfd. Kill and restart fail closed; there is no PID fallback (N3)."""


def require_pidfd() -> None:
    """Raise :class:`PidfdUnavailable` unless pidfd_open, pidfd_send_signal and waitid(P_PIDFD) all work here."""
    if not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal") and hasattr(os, "P_PIDFD")):
        raise PidfdUnavailable(f"pidfd is not available on {sys.platform}; worker control is refused")
    try:
        fd = os.pidfd_open(os.getpid())
    except OSError as exc:
        raise PidfdUnavailable(f"pidfd_open failed: {exc.strerror}") from exc
    os.close(fd)


def start_ticks(pid: int, proc: Path = Path("/proc")) -> int:
    """Field 22 of ``/proc/<pid>/stat``: the process start time in clock ticks since boot (Linux)."""
    raw = (proc / str(pid) / "stat").read_text()
    # The command name (field 2) may contain spaces and parentheses; fields resume after the last ')'.
    rest = raw[raw.rindex(")") + 2 :].split()
    return int(rest[19])


def open_fds(pid: int | None = None) -> list[int]:
    """Open descriptor numbers of a process (``/proc``) or of this process (``/dev/fd`` where there's no procfs)."""
    base = Path(f"/proc/{pid}/fd") if pid is not None else Path("/proc/self/fd")
    if not base.exists():
        if pid is not None:
            raise FileNotFoundError(base)
        base = Path("/dev/fd")
    return sorted(int(n) for n in os.listdir(base))
