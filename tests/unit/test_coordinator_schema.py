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
    conn.execute("UPDATE generation SET closure_id = 'c', closure_reason = 'expiry'")
    with pytest.raises(sqlite3.IntegrityError, match="generation_state_moves_forward_only"):
        conn.execute("UPDATE generation SET file_state = 'drained'")
    conn.execute("UPDATE generation SET file_state = 'closed'")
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


def test_a_generation_closes_only_with_an_intent(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="generation_closes_only_with_a_closure_intent"):
        conn.execute("UPDATE generation SET file_state = 'closed'")


def test_sandboxes_and_generations_are_permanent_and_fixed(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="generations_are_permanent"):
        conn.execute("DELETE FROM generation")
    with pytest.raises(sqlite3.IntegrityError, match="sandboxes_are_permanent"):
        conn.execute("DELETE FROM sandbox")
    for column in ("session_hash", "visitor_deadline"):
        with pytest.raises(sqlite3.IntegrityError, match="sandbox_identity_is_fixed"):
            conn.execute(f"UPDATE sandbox SET {column} = 'other'")


def test_replace_cannot_bypass_the_delete_triggers(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="sandboxes_are_permanent"):
        conn.execute(
            "REPLACE INTO sandbox (sandbox_id, session_hash, active_generation, status, visitor_deadline, created_at)"
            " VALUES ('s', 'h2', 1, 'open', 'y', 'y')"
        )


def test_a_lease_deadline_moves_only_when_it_starts(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO demo_lease (lease_id, sandbox_id, generation, source_address, source_prefix, state, deadline,"
        " created_at) VALUES ('l1', 's', 1, 'a', 'p', 'queued', 'd1', 'x')"
    )
    conn.execute("UPDATE demo_lease SET state = 'active', deadline = 'd2' WHERE lease_id = 'l1'")
    with pytest.raises(sqlite3.IntegrityError, match="lease_deadline_is_fixed"):
        conn.execute("UPDATE demo_lease SET deadline = 'd3' WHERE lease_id = 'l1'")


def test_leases_are_permanent_and_move_forward(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO demo_lease (lease_id, sandbox_id, generation, source_address, source_prefix, state, deadline,"
        " created_at) VALUES ('l1', 's', 1, 'a', 'p', 'active', 'd', 'x')"
    )
    conn.execute("UPDATE demo_lease SET state = 'ended' WHERE lease_id = 'l1'")
    with pytest.raises(sqlite3.IntegrityError, match="lease_state_moves_forward_only"):
        conn.execute("UPDATE demo_lease SET state = 'active' WHERE lease_id = 'l1'")
    with pytest.raises(sqlite3.IntegrityError, match="leases_are_permanent"):
        conn.execute("DELETE FROM demo_lease")
