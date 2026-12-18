"""What a failed kill-test run leaves behind, so a failure is never blind.

On a failed or timed-out case the harness adds one ``diagnostics`` observation to the receipt, before it stops the
coordinator: every sandbox's status, lease and breaker, the coordinator's alarms, the supervisor's registry, each
generation file's ``worker_run`` rows (starts, exits, signals and codes), its Approved actions and its receipts,
and the tail of each worker's stderr.

In production a worker's stderr is the service's journal. Only in the matrix does the test build of the worker
(``paused_worker.py``) send it to ``<state>/workers/<instance>.stderr``, which is read here.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from approval_gate import db
from approval_gate.coordinator import Coordinator

STDERR_TAIL_BYTES = 8_192
"""Enough for a traceback and two stack dumps from a stuck worker, while the receipt stays readable."""


def _error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def stderr_tails(directory: Path, tail_bytes: int = STDERR_TAIL_BYTES) -> list[dict[str, Any]]:
    """The last ``tail_bytes`` of each worker's stderr file, oldest file first."""
    if not directory.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.stderr"), key=lambda p: (p.stat().st_mtime_ns, p.name)):
        try:
            data = path.read_bytes()
        except OSError as exc:
            out.append({"instance": path.stem, "error": _error(exc)})
            continue
        out.append(
            {
                "instance": path.stem,
                "bytes": len(data),
                "tail": data[-tail_bytes:].decode("utf-8", errors="replace"),
            }
        )
    return out


def ledger_state(c: Coordinator, sandbox_id: str, generation: int) -> dict[str, Any]:
    """One generation file's worker runs, Approved actions and receipts, read in one snapshot."""
    path = c.ledger_path(sandbox_id, generation)
    state: dict[str, Any] = {"generation": generation, "file": path.name}
    if not path.exists():
        state["error"] = "file missing"
        return state
    try:
        with c.open_ledger(sandbox_id, generation) as led, db.read(led.conn):
            q = led.conn.execute
            state["worker_runs"] = [dict(r) for r in q("SELECT * FROM worker_run ORDER BY worker_run_id")]
            state["approved"] = [
                dict(r)
                for r in q(
                    "SELECT action_id, decided_by, decided_at FROM action WHERE state = 'Approved'"
                    " ORDER BY decided_at, action_id"
                )
            ]
            state["receipts"] = [
                dict(r)
                for r in q(
                    "SELECT action_id, settlement_status, reason, worker_run_id, settled_at FROM receipt"
                    " ORDER BY settled_at, action_id"
                )
            ]
    except Exception as exc:  # a diagnostic read must never hide the failure it describes
        state["error"] = _error(exc)
    return state


def children(c: Coordinator) -> list[dict[str, Any]] | str:
    try:
        registry = list(getattr(c.supervisor, "registry", {}).values())
    except Exception as exc:
        return _error(exc)
    return [
        {
            "sandbox_id": ch.sandbox_id,
            "generation": ch.generation,
            "kind": ch.kind,
            "instance": ch.instance_id,
            "pid": ch.pid,
            "start_ticks": ch.start_ticks,
            "worker_run_id": ch.worker_run_id,
            "started_at": ch.started_at,
            "reaped": getattr(ch, "reaped", None),
            "exited": ch.exited.done(),
        }
        for ch in registry
    ]


def coordinator_state(c: Coordinator) -> dict[str, Any]:
    state: dict[str, Any] = {"alarms": list(c.alarms), "children": children(c), "sandboxes": []}
    try:
        sandboxes = c.sandboxes()
    except Exception as exc:
        state["sandboxes"] = _error(exc)
        return state
    for s in sandboxes:
        entry: dict[str, Any] = {
            "sandbox_id": s.sandbox_id,
            "status": s.status,
            "active_generation": s.active_generation,
        }
        try:
            lease = c.lease(s.sandbox_id)
            entry["lease"] = (
                None
                if lease is None
                else {"state": lease.state, "generation": lease.generation, "deadline": lease.deadline}
            )
            entry["breaker"] = c.breaker(s.sandbox_id)
        except Exception as exc:
            entry["error"] = _error(exc)
        entry["generations"] = [ledger_state(c, s.sandbox_id, g) for g in range(1, s.active_generation + 1)]
        state["sandboxes"].append(entry)
    return state


def collect(coordinators: Iterable[Coordinator], stderr_dir: Path) -> dict[str, Any]:
    """Everything above, for each coordinator still open, then the worker stderr tails."""
    return {
        "coordinators": [coordinator_state(c) for c in coordinators if c._conn is not None],
        "worker_stderr": stderr_tails(stderr_dir),
    }
