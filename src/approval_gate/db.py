"""SQLite connections under the architecture's transaction contract (section 6, platform ADR 001).

- Every connection is opened with ``isolation_level=None``: the driver never begins or commits on its own.
- Writers run ``BEGIN IMMEDIATE`` ... ``COMMIT`` and ``ROLLBACK`` on any exception before the connection is reused.
- Every writer checks ``journal_mode=wal``, ``synchronous=FULL``, ``foreign_keys=ON``, ``recursive_triggers=ON``
  and its ``busy_timeout``. Recursive triggers make ``REPLACE`` fire the delete triggers, so ``INSERT OR REPLACE``
  can't silently overwrite an append-only row or reopen a closed generation.
- A lock timeout acknowledges nothing: it raises :class:`LockTimeout`, which the API turns into a retryable 503.
- Reads run in a short read transaction that ends before the caller can await anything.
"""

from __future__ import annotations

import sqlite3
import urllib.parse
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from importlib import resources
from pathlib import Path
from typing import Any

SYNCHRONOUS_FULL = 2


class StorageError(RuntimeError):
    """An operational storage failure. It never becomes a domain-conflict receipt."""


class LockTimeout(StorageError):
    """The write lock wasn't obtained within ``busy_timeout``. Nothing was acknowledged; retry."""


class PragmaError(StorageError):
    """A connection's effective settings don't match the contract."""


def _is_busy(exc: sqlite3.OperationalError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    primary = code & 0xFF if isinstance(code, int) else None  # extended codes keep the primary in the low byte
    return primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or "database is locked" in str(exc)


def connect(path: Path, *, busy_timeout_ms: int, create: bool = False) -> sqlite3.Connection:
    """Open ``path`` with the contract's settings and check that they took effect.

    ``create=False`` refuses to create a missing file, so a read or a stale pointer can never allocate state.
    """
    if busy_timeout_ms <= 0:
        raise ValueError("busy_timeout_ms must be positive")
    mode = "rwc" if create else "rw"
    try:
        conn = sqlite3.connect(
            f"file:{urllib.parse.quote(str(path))}?mode={mode}",
            uri=True,
            isolation_level=None,
            timeout=busy_timeout_ms / 1000,
            check_same_thread=True,
        )
    except sqlite3.OperationalError as exc:
        raise StorageError(f"cannot open {path.name}: {exc}") from exc
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA recursive_triggers = ON")
        verify_pragmas(conn, busy_timeout_ms)
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise StorageError(f"cannot use {path.name}: {exc}") from exc
    except BaseException:
        conn.close()
        raise
    return conn


def effective_pragmas(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
        "synchronous": conn.execute("PRAGMA synchronous").fetchone()[0],
        "foreign_keys": conn.execute("PRAGMA foreign_keys").fetchone()[0],
        "busy_timeout": conn.execute("PRAGMA busy_timeout").fetchone()[0],
        "recursive_triggers": conn.execute("PRAGMA recursive_triggers").fetchone()[0],
    }


def verify_pragmas(conn: sqlite3.Connection, busy_timeout_ms: int) -> None:
    got = effective_pragmas(conn)
    want = {
        "journal_mode": "wal",
        "synchronous": SYNCHRONOUS_FULL,
        "foreign_keys": 1,
        "busy_timeout": int(busy_timeout_ms),
        "recursive_triggers": 1,
    }
    if got != want:
        raise PragmaError(f"effective settings {got} differ from {want}")


@contextmanager
def write(conn: sqlite3.Connection, busy_timeout_ms: int) -> Iterator[sqlite3.Connection]:
    """One ``BEGIN IMMEDIATE`` transaction. Commits on success; rolls back on any exception and re-raises."""
    if conn.in_transaction:
        raise StorageError("a transaction is already open on this connection")
    try:
        verify_pragmas(conn, busy_timeout_ms)
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, sqlite3.OperationalError) and _is_busy(exc):
            raise LockTimeout("write lock not obtained") from exc
        raise StorageError(str(exc)) from exc
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException as exc:
        if conn.in_transaction:
            with suppress(sqlite3.Error):  # never let a failed rollback hide the original error
                conn.execute("ROLLBACK")
        if isinstance(exc, sqlite3.OperationalError) and _is_busy(exc):
            raise LockTimeout("lock lost before commit") from exc
        if isinstance(exc, sqlite3.DatabaseError) and not isinstance(exc, sqlite3.IntegrityError):
            # Disk full, I/O errors, corruption: operational, whether at BEGIN, in the body or at COMMIT.
            raise StorageError(str(exc)) from exc
        raise


@contextmanager
def read(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """A short read transaction. It always ends (with ROLLBACK, so it can never commit a write) before the block's
    caller regains control."""
    if conn.in_transaction:
        raise StorageError("a transaction is already open on this connection")
    try:
        conn.execute("BEGIN")
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, sqlite3.OperationalError) and _is_busy(exc):
            raise LockTimeout("read snapshot not obtained") from exc
        raise StorageError(str(exc)) from exc
    try:
        yield conn
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, sqlite3.IntegrityError):
            raise
        if isinstance(exc, sqlite3.OperationalError) and _is_busy(exc):
            raise LockTimeout("read interrupted by a lock") from exc
        raise StorageError(str(exc)) from exc
    finally:
        if conn.in_transaction:
            with suppress(sqlite3.Error):
                conn.execute("ROLLBACK")


def fetch_page(conn: sqlite3.Connection, sql: str, params: Sequence[Any], *, limit: int) -> list[sqlite3.Row]:
    """Run one bounded query in its own read transaction and return fully materialised rows."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    with read(conn):
        cursor = conn.execute(f"{sql} LIMIT ?", (*params, limit))
        try:
            return cursor.fetchall()
        finally:
            cursor.close()


def schema_sql(name: str) -> str:
    return resources.files("approval_gate.schema").joinpath(name).read_text(encoding="utf-8")


def statements(script: str) -> list[str]:
    """Split a schema script into complete statements (trigger bodies included) without running it.

    ``executescript`` would commit an open transaction first, so schema creation runs statement by statement
    inside the caller's own transaction instead.
    """
    out: list[str] = []
    buf = ""
    for line in script.splitlines(keepends=True):
        if not buf and (not line.strip() or line.lstrip().startswith("--")):
            continue
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        raise ValueError("schema script ends with an incomplete statement")
    return out


def apply_schema(conn: sqlite3.Connection, name: str) -> None:
    """Run a schema script's statements on ``conn``. The caller holds the write transaction."""
    if not conn.in_transaction:
        raise StorageError("apply_schema must run inside the caller's write transaction")
    for stmt in statements(schema_sql(name)):
        conn.execute(stmt)
