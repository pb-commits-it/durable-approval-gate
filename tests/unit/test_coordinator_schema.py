import sqlite3
from pathlib import Path

import pytest

from approval_gate import db


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = db.connect(tmp_path / "coordinator.db", busy_timeout_ms=500, create=True)
    with db.write(c, 500):
        db.apply_schema(c, "coordinator_v1.sql")
        c.execute(
            "INSERT INTO sandbox (sandbox_id, session_hash, active_generation, status, visitor_deadline, created_at)"
            " VALUES ('s', 'h', 1, 'open', 'x', 'x')"
        )
        c.execute(
            "INSERT INTO generation (sandbox_id, generation, file_state, created_at) VALUES ('s', 1, 'ready', 'x')"
        )
    return c


def test_pointer_moves_only_past_a_drained_generation(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="pointer_advances_only_past_a_drained_generation"):
        conn.execute("UPDATE sandbox SET active_generation = 2")
    conn.execute("UPDATE generation SET file_state = 'closed', closure_id = 'c', closure_reason = 'reset'")
    with pytest.raises(sqlite3.IntegrityError, match="pointer_advances_only_past_a_drained_generation"):
        conn.execute("UPDATE sandbox SET active_generation = 2")
    conn.execute("UPDATE generation SET file_state = 'drained'")
    with pytest.raises(sqlite3.IntegrityError, match="pointer_advances_only_past_a_drained_generation"):
        conn.execute("UPDATE sandbox SET active_generation = 3")
    conn.execute("UPDATE sandbox SET active_generation = 2")


def test_generation_states_move_forward_only(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="generation_state_moves_forward_only"):
        conn.execute("UPDATE generation SET file_state = 'drained'")
    conn.execute("UPDATE generation SET file_state = 'closed', closure_id = 'c', closure_reason = 'expiry'")
    with pytest.raises(sqlite3.IntegrityError, match="generation_state_moves_forward_only"):
        conn.execute("UPDATE generation SET file_state = 'ready'")


def test_a_closure_intent_is_not_replaced(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE generation SET closure_id = 'c1', closure_reason = 'reset'")
    with pytest.raises(sqlite3.IntegrityError, match="closure_intent_is_fixed"):
        conn.execute("UPDATE generation SET closure_id = 'c2'")


def test_one_open_demo_lease_per_sandbox(conn: sqlite3.Connection) -> None:
    sql = (
        "INSERT INTO demo_lease (lease_id, sandbox_id, generation, source_address, source_prefix, state, deadline,"
        " created_at) VALUES (?, 's', 1, 'a', 'p', 'active', 'x', 'x')"
    )
    conn.execute(sql, ("l1",))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute(sql, ("l2",))
