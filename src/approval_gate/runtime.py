"""Runtime requirements, checked at startup and printed as JSON in CI (ADR 008, architecture section 10).

The pinned interpreter is a uv-managed standalone CPython 3.12 build. Its bundled ``libsqlite3`` must be
at least 3.37 (``STRICT`` tables). The pidfd primitives are reported, not required here: the supervisor
refuses to run without them (D5), and that refusal is a tested negative control, not a fallback.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import signal
import sqlite3
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

MIN_SQLITE = (3, 37, 0)
PYTHON_SERIES = (3, 12)


class RuntimeRequirementError(RuntimeError):
    """The interpreter or its SQLite build can't run this service."""


@dataclass(frozen=True)
class RuntimeReport:
    python: str
    implementation: str
    platform: str
    sqlite_version: str
    sqlite_compile_options: list[str]
    pidfd_open: bool
    pidfd_send_signal: bool
    waitid_p_pidfd: bool

    @property
    def pidfd_available(self) -> bool:
        return self.pidfd_open and self.pidfd_send_signal and self.waitid_p_pidfd


def parse_version(text: str) -> tuple[int, ...]:
    """``3.50.4`` or a four-part sub-patch release such as ``3.45.3.1``; anything else is refused."""
    parts = text.split(".")
    if len(parts) not in (3, 4) or not all(p.isascii() and p.isdigit() for p in parts):
        raise RuntimeRequirementError(f"unrecognised version {text!r}")
    return tuple(int(p) for p in parts)


def compile_options() -> list[str]:
    conn = sqlite3.connect(":memory:")
    try:
        return sorted(str(row[0]) for row in conn.execute("PRAGMA compile_options"))
    finally:
        conn.close()


def report() -> RuntimeReport:
    return RuntimeReport(
        python=platform.python_version(),
        implementation=platform.python_implementation(),
        platform=sys.platform,
        sqlite_version=sqlite3.sqlite_version,
        sqlite_compile_options=compile_options(),
        pidfd_open=hasattr(os, "pidfd_open"),
        pidfd_send_signal=hasattr(signal, "pidfd_send_signal"),
        waitid_p_pidfd=hasattr(os, "P_PIDFD") and hasattr(os, "waitid"),
    )


def require(rep: RuntimeReport) -> None:
    """Raise unless the runtime meets the fixed requirements."""
    if rep.implementation != "CPython":
        raise RuntimeRequirementError(f"needs CPython, found {rep.implementation}")
    try:
        major, minor = (int(p) for p in rep.python.split(".")[:2])
    except ValueError as exc:
        raise RuntimeRequirementError(f"unrecognised Python version {rep.python!r}") from exc
    if (major, minor) != PYTHON_SERIES:
        raise RuntimeRequirementError(
            f"needs Python {PYTHON_SERIES[0]}.{PYTHON_SERIES[1]}, found {rep.python}"
        )
    if parse_version(rep.sqlite_version) < MIN_SQLITE:
        raise RuntimeRequirementError(f"needs SQLite >= 3.37.0 for STRICT tables, found {rep.sqlite_version}")
    if "THREADSAFE=0" in rep.sqlite_compile_options:
        raise RuntimeRequirementError("SQLite was built without thread safety")


def wal_supported(directory: Path) -> bool:
    """Open a scratch database in ``directory`` and confirm WAL mode and STRICT typing take effect.

    Any failure to create or use the scratch database (a missing or read-only directory, a filesystem without
    WAL support) is reported as False, never as an exception.
    """
    try:
        return _wal_probe(directory)
    except (OSError, sqlite3.Error):
        return False


def _wal_probe(directory: Path) -> bool:
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        conn = sqlite3.connect(Path(scratch) / "probe.db", isolation_level=None)
        try:
            mode = conn.execute("PRAGMA journal_mode=wal").fetchone()[0]
            conn.execute("CREATE TABLE t (n INTEGER NOT NULL) STRICT")
            try:
                conn.execute("INSERT INTO t VALUES ('not a number')")
            except sqlite3.IntegrityError:
                strict = True
            else:
                strict = False
            return bool(mode == "wal" and strict)
        finally:
            conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check and print the runtime this service would run on.")
    parser.add_argument(
        "--wal-dir", type=Path, help="also confirm WAL mode works on this directory's filesystem"
    )
    ns = parser.parse_args(argv)
    rep = report()
    result: dict[str, object] = {**asdict(rep), "pidfd_available": rep.pidfd_available}
    status = 0
    try:
        require(rep)
        result["requirements"] = "met"
    except RuntimeRequirementError as exc:
        result["requirements"] = f"not met: {exc}"
        status = 1
    if ns.wal_dir is not None:
        wal = wal_supported(ns.wal_dir)
        result["wal_on_dir"] = wal
        if not wal:
            status = 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
