import sqlite3
import threading
from pathlib import Path

import pytest

from approval_gate import db


def test_connect_applies_and_checks_the_contract(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "a.db", busy_timeout_ms=1234, create=True)
    assert db.effective_pragmas(conn) == {
        "journal_mode": "wal",
        "synchronous": 2,
        "foreign_keys": 1,
        "busy_timeout": 1234,
        "recursive_triggers": 1,
    }
    assert conn.isolation_level is None


def test_a_changed_setting_is_caught_before_the_next_write(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "a.db", busy_timeout_ms=500, create=True)
    conn.execute("PRAGMA synchronous = NORMAL")
    with pytest.raises(db.PragmaError), db.write(conn, 500):
        pass
    assert not conn.in_transaction


def test_missing_file_is_never_created_without_create(tmp_path: Path) -> None:
    with pytest.raises(db.StorageError):
        db.connect(tmp_path / "absent.db", busy_timeout_ms=500)
    assert not (tmp_path / "absent.db").exists()


def test_write_commits_or_rolls_back(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "a.db", busy_timeout_ms=500, create=True)
    with db.write(conn, 500):
        conn.execute("CREATE TABLE t (n INTEGER NOT NULL) STRICT")
    with pytest.raises(RuntimeError), db.write(conn, 500):
        conn.execute("INSERT INTO t VALUES (1)")
        raise RuntimeError("boom")
    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0


def test_lock_timeout_acknowledges_nothing(tmp_path: Path) -> None:
    path = tmp_path / "a.db"
    a = db.connect(path, busy_timeout_ms=2000, create=True)
    with db.write(a, 2000):
        a.execute("CREATE TABLE t (n INTEGER NOT NULL) STRICT")
    b = db.connect(path, busy_timeout_ms=50)
    holding = threading.Event()
    release = threading.Event()

    def hold() -> None:
        c = db.connect(path, busy_timeout_ms=2000)
        with db.write(c, 2000):
            c.execute("INSERT INTO t VALUES (1)")
            holding.set()
            release.wait(5)
        c.close()

    t = threading.Thread(target=hold)
    t.start()
    assert holding.wait(5)
    with pytest.raises(db.LockTimeout), db.write(b, 50):
        b.execute("INSERT INTO t VALUES (2)")
    release.set()
    t.join()
    assert not b.in_transaction
    assert [r[0] for r in a.execute("SELECT n FROM t")] == [1]


def test_read_ends_its_transaction(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "a.db", busy_timeout_ms=500, create=True)
    with db.read(conn):
        assert conn.in_transaction
    assert not conn.in_transaction


def test_fetch_page_is_bounded_and_ends_the_read(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "a.db", busy_timeout_ms=500, create=True)
    with db.write(conn, 500):
        conn.execute("CREATE TABLE t (n INTEGER NOT NULL) STRICT")
        conn.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(50)])
    rows = db.fetch_page(conn, "SELECT n FROM t ORDER BY n", (), limit=7)
    assert [r[0] for r in rows] == list(range(7))
    assert not conn.in_transaction
    with pytest.raises(ValueError):
        db.fetch_page(conn, "SELECT n FROM t", (), limit=0)


def test_schema_splits_into_complete_statements_including_triggers() -> None:
    text = db.schema_sql("ledger_v1.sql")
    stmts = db.statements(text)
    assert sum(s.startswith("CREATE TRIGGER") for s in stmts) == text.count("CREATE TRIGGER")
    assert sum(s.startswith("CREATE TABLE") for s in stmts) == text.count("CREATE TABLE")
    assert all(sqlite3.complete_statement(s) for s in stmts)
    with pytest.raises(ValueError):
        db.statements("CREATE TABLE t (n INTEGER")


def test_schema_needs_the_callers_transaction(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "a.db", busy_timeout_ms=500, create=True)
    with pytest.raises(db.StorageError):
        db.apply_schema(conn, "ledger_v1.sql")


def test_a_read_block_never_commits_a_write(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "a.db", busy_timeout_ms=500, create=True)
    with db.write(conn, 500):
        conn.execute("CREATE TABLE t (n INTEGER NOT NULL) STRICT")
    with db.read(conn):
        conn.execute("INSERT INTO t VALUES (1)")  # a mistake inside a read block
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0


def test_extended_lock_codes_count_as_busy() -> None:
    exc = sqlite3.OperationalError("database table is locked")
    exc.sqlite_errorcode = 262  # SQLITE_LOCKED_SHAREDCACHE
    assert db._is_busy(exc)


def test_paths_with_uri_characters_open_the_right_file(tmp_path: Path) -> None:
    odd = tmp_path / "a?b#c%d.db"
    db.connect(odd, busy_timeout_ms=500, create=True).close()
    assert odd.exists()


def test_a_file_that_is_not_a_database_is_an_operational_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 100)
    with pytest.raises(db.StorageError, match="cannot use"):
        db.connect(bad, busy_timeout_ms=500)


def test_operational_errors_inside_a_transaction_are_storage_errors(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "a.db", busy_timeout_ms=500, create=True)
    with pytest.raises(db.StorageError), db.write(conn, 500):
        conn.execute("SELECT * FROM no_such_table")
    with pytest.raises(db.StorageError), db.read(conn):
        conn.execute("SELECT * FROM no_such_table")
    assert not conn.in_transaction
    with db.write(conn, 500):
        conn.execute("CREATE TABLE t (n INTEGER NOT NULL CHECK (n > 0)) STRICT")
    with pytest.raises(sqlite3.IntegrityError), db.write(conn, 500):  # refusals stay what they are
        conn.execute("INSERT INTO t VALUES (0)")


def test_a_file_that_is_not_a_database_is_an_operational_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 100)
    with pytest.raises(db.StorageError, match="cannot use"):
        db.connect(bad, busy_timeout_ms=500)
