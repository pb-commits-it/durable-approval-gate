"""The coordinator: sandboxes, generation pointers, closure and drain scheduling, leases and breakers (D4, D6).

Storage (architecture section 5)::

    <state>/ledger/v1/coordinator.db             sandboxes, generations and closure intents, leases, breakers
    <state>/ledger/v1/sbx/<sandbox>_<g>.db       one file per mutated (sandbox, generation)

Closure order for reset and expiry (section 6), each step idempotent so a restart can resume it:

1. in ``<sandbox>_<g>.db``: close admission and expire ``Waiting`` (the authoritative closure point);
2. kill and reap g's demo worker through its pidfd; its slot is released after the reap;
3. drain every ``Approved`` action in recovery slots, retrying operational failures with backoff;
4. ``PRAGMA wal_checkpoint(TRUNCATE)``, checked, retried while a reader holds it; WAL and SHM are never deleted;
5. in ``coordinator.db``: advance the pointer to g+1 (reset) or mark the sandbox inactive (expiry). The next
   generation's file is created lazily, by the next admitted mutating request.

Restart reconciliation resumes any of these and never picks fresh state; an inconsistency closes that sandbox's
admission and raises an alarm. The per-sandbox breaker opens after ``BREAKER_FAILURES`` consecutive operational
failures; it closes only that sandbox's admission, keeps its accepted work, and yields the retry slot.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol

from . import config, db
from .ledger import Ledger, utc_now
from .seed import CLIENT_A, SeedData
from .supervisor import Child, Kind, NoLiveWorker, PidfdUnavailable, SlotsFull, WorkerExit

Status = Literal["open", "closing", "inactive", "breaker_open"]


class AdmissionRefused(Exception):
    """This sandbox can't take new work right now; ``reason`` says why (the API maps it to a status code)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class LeaseRefused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SupervisorLike(Protocol):
    async def spawn(self, sandbox_id: str, generation: int, kind: Kind, ledger_path: Path) -> Child: ...

    async def kill(self, sandbox_id: str, generation: int, *, kind: Kind = "demo", why: str) -> WorkerExit: ...

    async def wait_exit(self, child: Child, timeout_ms: int | None = None) -> WorkerExit: ...

    def live(self, sandbox_id: str, generation: int, kind: Kind = "demo") -> Child | None: ...

    def wake(self, sandbox_id: str, generation: int) -> None: ...

    async def shutdown(self) -> None: ...


@dataclass(frozen=True)
class Sandbox:
    sandbox_id: str
    session_hash: str
    active_generation: int
    status: Status
    visitor_deadline: str
    created_at: str


@dataclass(frozen=True)
class Generation:
    sandbox_id: str
    generation: int
    file_state: str
    closure_id: str | None
    closure_reason: str | None
    closure_requested_at: str | None
    closed_at: str | None
    drained_at: str | None
    checkpointed_at: str | None
    retain_until: str | None
    created_at: str


@dataclass(frozen=True)
class Lease:
    lease_id: str
    sandbox_id: str
    generation: int
    state: str
    deadline: str
    created_at: str


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _plus(ts: str, seconds: float) -> str:
    return (_parse(ts) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Coordinator:
    def __init__(
        self,
        state_dir: Path,
        *,
        supervisor: SupervisorLike,
        seed: SeedData = CLIENT_A,
        busy_timeout_ms: int = config.BUSY_TIMEOUT.value,
        breaker_failures: int = config.BREAKER_FAILURES.value,
        drain_backoff_ms: int = config.DRAIN_BACKOFF.value,
        checkpoint_retry_ms: int = config.CHECKPOINT_RETRY.value,
        visitor_lifetime_s: int = config.VISITOR_LIFETIME.value,
        lease_s: int = config.LEASE_SECONDS.value,
        retention_s: int = config.RETENTION.value,
    ) -> None:
        self.root = state_dir
        self.ledger_dir = state_dir / "ledger" / "v1"
        self.sbx_dir = self.ledger_dir / "sbx"
        self.supervisor = supervisor
        self.seed = seed
        self.busy_timeout_ms = busy_timeout_ms
        self.breaker_failures = breaker_failures
        self.drain_backoff_ms = drain_backoff_ms
        self.checkpoint_retry_ms = checkpoint_retry_ms
        self.visitor_lifetime_s = visitor_lifetime_s
        self.lease_s = lease_s
        self.retention_s = retention_s
        self.alarms: list[dict[str, str]] = []
        self.closures: dict[str, asyncio.Task[None]] = {}
        self._conn: sqlite3.Connection | None = None

    # ---- storage ------------------------------------------------------------------------------------------------

    def open(self) -> None:
        self.sbx_dir.mkdir(parents=True, exist_ok=True)
        self._conn = db.connect(self.ledger_dir / "coordinator.db", busy_timeout_ms=self.busy_timeout_ms, create=True)
        with db.write(self._conn, self.busy_timeout_ms):
            if not self._conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'sandbox'").fetchone():
                db.apply_schema(self._conn, "coordinator_v1.sql")

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise db.StorageError("coordinator is not open")
        return self._conn

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with db.write(self.conn, self.busy_timeout_ms) as c:
            yield c

    def ledger_path(self, sandbox_id: str, generation: int) -> Path:
        return self.sbx_dir / f"{sandbox_id}_{generation}.db"

    def open_ledger(self, sandbox_id: str, generation: int) -> Ledger:
        """Open an existing generation file. Never creates one: reads and stale pointers allocate nothing."""
        return Ledger.open(self.ledger_path(sandbox_id, generation), busy_timeout_ms=self.busy_timeout_ms)

    def alarm(self, kind: str, sandbox_id: str, detail: str) -> None:
        self.alarms.append({"at": utc_now(), "kind": kind, "sandbox_id": sandbox_id, "detail": detail})
        del self.alarms[:-100]

    # ---- reads ----------------------------------------------------------------------------------------------------

    def _one(self, sql: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
        with db.read(self.conn):
            row: sqlite3.Row | None = self.conn.execute(sql, params).fetchone()
            return row

    def sandbox(self, sandbox_id: str) -> Sandbox | None:
        row = self._one("SELECT * FROM sandbox WHERE sandbox_id = ?", (sandbox_id,))
        return None if row is None else Sandbox(**dict(row))

    def sandbox_by_session(self, session_hash: str) -> Sandbox | None:
        row = self._one("SELECT * FROM sandbox WHERE session_hash = ?", (session_hash,))
        return None if row is None else Sandbox(**dict(row))

    def generation(self, sandbox_id: str, generation: int) -> Generation | None:
        row = self._one("SELECT * FROM generation WHERE sandbox_id = ? AND generation = ?", (sandbox_id, generation))
        return None if row is None else Generation(**dict(row))

    def breaker(self, sandbox_id: str) -> dict[str, Any]:
        row = self._one("SELECT failures, opened_at, last_error FROM breaker WHERE sandbox_id = ?", (sandbox_id,))
        return dict(row) if row is not None else {"failures": 0, "opened_at": None, "last_error": None}

    def lease(self, sandbox_id: str) -> Lease | None:
        row = self._one(
            "SELECT lease_id, sandbox_id, generation, state, deadline, created_at FROM demo_lease"
            " WHERE sandbox_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (sandbox_id,),
        )
        return None if row is None else Lease(**dict(row))

    def sandboxes(self) -> list[Sandbox]:
        with db.read(self.conn):
            return [Sandbox(**dict(r)) for r in self.conn.execute("SELECT * FROM sandbox ORDER BY created_at")]

    # ---- sandboxes and lazy generations ---------------------------------------------------------------------------

    async def create_sandbox(self, session_hash: str, *, now: str | None = None) -> tuple[Sandbox, bool]:
        """Create the visitor's sandbox and generation 1, or return the one they already have."""
        now = now or utc_now()
        existing = self.sandbox_by_session(session_hash)
        if existing is not None:
            return existing, False
        sandbox_id = f"sbx-{secrets.token_hex(4)}"
        with self._write() as c:
            c.execute(
                "INSERT INTO sandbox (sandbox_id, session_hash, active_generation, status, visitor_deadline,"
                " created_at) VALUES (?, ?, 1, 'open', ?, ?)",
                (sandbox_id, session_hash, _plus(now, self.visitor_lifetime_s), now),
            )
            c.execute(
                "INSERT INTO generation (sandbox_id, generation, file_state, created_at) VALUES (?, 1, 'creating', ?)",
                (sandbox_id, now),
            )
            c.execute("INSERT INTO breaker (sandbox_id) VALUES (?)", (sandbox_id,))
        await self._materialize(sandbox_id, 1, now)
        sandbox = self.sandbox(sandbox_id)
        assert sandbox is not None
        return sandbox, True

    async def _materialize(self, sandbox_id: str, generation: int, now: str) -> None:
        """Finish creating a generation file; safe to repeat after an interruption."""
        sandbox = self.sandbox(sandbox_id)
        assert sandbox is not None
        path = self.ledger_path(sandbox_id, generation)

        def create() -> None:
            with Ledger.open(path, create=True, busy_timeout_ms=self.busy_timeout_ms) as led:
                led.create(
                    sandbox_id=sandbox_id,
                    generation=generation,
                    visitor_deadline=sandbox.visitor_deadline,
                    seed=self.seed,
                    now=now,
                )

        await asyncio.to_thread(create)
        with self._write() as c:
            c.execute(
                "UPDATE generation SET file_state = 'ready' WHERE sandbox_id = ? AND generation = ?"
                " AND file_state = 'creating'",
                (sandbox_id, generation),
            )

    def check_admission(self, sandbox: Sandbox, now: str | None = None) -> None:
        now = now or utc_now()
        if sandbox.status == "breaker_open":
            raise AdmissionRefused("breaker_open")
        if sandbox.status == "closing":
            raise AdmissionRefused("closing")
        if sandbox.status == "inactive" or now >= sandbox.visitor_deadline:
            raise AdmissionRefused("expired")

    async def admit_mutation(self, sandbox: Sandbox, *, now: str | None = None) -> int:
        """Check admission, then make sure the active generation's file exists (lazy creation). Returns g."""
        now = now or utc_now()
        self.check_admission(sandbox, now)
        g = sandbox.active_generation
        row = self.generation(sandbox.sandbox_id, g)
        if row is None:
            with self._write() as c:
                c.execute(
                    "INSERT OR IGNORE INTO generation (sandbox_id, generation, file_state, created_at)"
                    " VALUES (?, ?, 'creating', ?)",
                    (sandbox.sandbox_id, g, now),
                )
            row = self.generation(sandbox.sandbox_id, g)
            assert row is not None
        if row.file_state == "creating":
            await self._materialize(sandbox.sandbox_id, g, now)
        elif row.file_state != "ready":
            raise AdmissionRefused("closing")
        return g

    # ---- closure --------------------------------------------------------------------------------------------------

    async def request_closure(self, sandbox_id: str, reason: str, *, now: str | None = None) -> str:
        """Record the closure intent for the active generation and start (or rejoin) the closure."""
        now = now or utc_now()
        sandbox = self.sandbox(sandbox_id)
        if sandbox is None:
            raise KeyError(sandbox_id)
        g = sandbox.active_generation
        row = self.generation(sandbox_id, g)
        if row is None or row.file_state == "creating":
            # Nothing was ever admitted to this generation: there's no file to close or drain.
            if reason == "reset":
                return "nothing-to-close"
            with self._write() as c:
                c.execute("UPDATE sandbox SET status = 'inactive' WHERE sandbox_id = ?", (sandbox_id,))
            return "nothing-to-close"
        if row.closure_id is not None:
            closure_id = row.closure_id
        else:
            closure_id = f"cl-{secrets.token_hex(6)}"
            with self._write() as c:
                c.execute(
                    "UPDATE generation SET closure_id = ?, closure_reason = ?, closure_requested_at = ?"
                    " WHERE sandbox_id = ? AND generation = ? AND closure_id IS NULL",
                    (closure_id, reason, now, sandbox_id, g),
                )
                c.execute(
                    "UPDATE sandbox SET status = 'closing' WHERE sandbox_id = ? AND status = 'open'", (sandbox_id,)
                )
        self._start_closure(sandbox_id, g)
        return closure_id

    def _start_closure(self, sandbox_id: str, generation: int) -> None:
        task = self.closures.get(sandbox_id)
        if task is None or task.done():
            self.closures[sandbox_id] = asyncio.get_running_loop().create_task(self._closure(sandbox_id, generation))

    async def wait_closure(self, sandbox_id: str) -> None:
        task = self.closures.get(sandbox_id)
        if task is not None:
            await task

    async def _closure(self, sandbox_id: str, g: int) -> None:
        row = self.generation(sandbox_id, g)
        assert row is not None and row.closure_id is not None and row.closure_reason is not None
        closure_id, reason = row.closure_id, row.closure_reason
        path = self.ledger_path(sandbox_id, g)

        # Step 1: the authoritative closure point, inside the generation's own file.
        if row.file_state == "ready":

            def close_admission() -> None:
                with Ledger.open(path, busy_timeout_ms=self.busy_timeout_ms) as led:
                    led.close_admission(closure_id=closure_id, reason=reason, now=utc_now())

            if not await self._attempt(sandbox_id, close_admission):
                return
            with self._write() as c:
                c.execute(
                    "UPDATE generation SET file_state = 'closed', closed_at = ? WHERE sandbox_id = ? AND generation = ?"
                    " AND file_state = 'ready'",
                    (utc_now(), sandbox_id, g),
                )

        # Step 2: no more kill or restart for g (status is 'closing'); reap its demo worker before draining.
        if self.supervisor.live(sandbox_id, g, "demo") is not None:
            with contextlib.suppress(NoLiveWorker):
                await self.supervisor.kill(sandbox_id, g, kind="demo", why=f"generation closing ({reason})")
        self._end_lease(sandbox_id, "ended")

        # Step 3: drain every Approved action to a terminal receipt.
        row = self.generation(sandbox_id, g)
        assert row is not None
        if row.file_state == "closed" and not await self._drain(sandbox_id, g, path):
            return

        # Step 4: checkpoint and truncate the WAL; a busy result is reported and retried, never bypassed.
        if row.file_state == "closed":
            while True:
                cp = await asyncio.to_thread(self._checkpoint, path)
                if cp:
                    break
                self.alarm("checkpoint_busy", sandbox_id, f"generation {g}: WAL checkpoint busy; retrying")
                await asyncio.sleep(self.checkpoint_retry_ms / 1000)
            now = utc_now()
            with self._write() as c:
                c.execute(
                    "UPDATE generation SET file_state = 'drained', drained_at = ?, checkpointed_at = ?,"
                    " retain_until = ? WHERE sandbox_id = ? AND generation = ? AND file_state = 'closed'",
                    (now, now, _plus(now, self.retention_s), sandbox_id, g),
                )

        # Step 5: advance the pointer (reset) or retire the sandbox (expiry, schema cutover).
        with self._write() as c:
            if reason == "reset":
                c.execute(
                    "UPDATE sandbox SET active_generation = ?, status = 'open'"
                    " WHERE sandbox_id = ? AND active_generation = ?",
                    (g + 1, sandbox_id, g),
                )
            else:
                c.execute("UPDATE sandbox SET status = 'inactive' WHERE sandbox_id = ?", (sandbox_id,))
            c.execute("UPDATE breaker SET failures = 0 WHERE sandbox_id = ?", (sandbox_id,))

    def _checkpoint(self, path: Path) -> bool:
        with Ledger.open(path, busy_timeout_ms=self.busy_timeout_ms) as led:
            return led.checkpoint_truncate().complete

    async def _drain(self, sandbox_id: str, g: int, path: Path) -> bool:
        """Run recovery workers until no Approved action is left. False if the sandbox's breaker opened."""
        while await asyncio.to_thread(self._approved, path) > 0:
            if (s := self.sandbox(sandbox_id)) is not None and s.status == "breaker_open":
                return False
            try:
                child = await self.supervisor.spawn(sandbox_id, g, "drain", path)
            except SlotsFull:
                await asyncio.sleep(self.drain_backoff_ms / 1000)
                continue
            except PidfdUnavailable as exc:
                # No fallback (D5): without pidfd no worker can drain. Accepted work stays Approved, and the
                # sandbox's breaker opens with the reason, so health and the console report it.
                self.alarm("worker_control_unavailable", sandbox_id, str(exc))
                failures = self._record_failure(sandbox_id, f"PidfdUnavailable: {exc}")
                if failures >= self.breaker_failures:
                    return False
                await asyncio.sleep(self.drain_backoff_ms * 2 ** (failures - 1) / 1000)
                continue
            exit_ = await child.exited
            if exit_.code == 0:
                self._record_success(sandbox_id)
            else:
                failures = self._record_failure(sandbox_id, f"drain worker exit {exit_.code} signal {exit_.signal}")
                if failures >= self.breaker_failures:
                    return False
                await asyncio.sleep(self.drain_backoff_ms * 2 ** (failures - 1) / 1000)
        return True

    def _approved(self, path: Path) -> int:
        with Ledger.open(path, busy_timeout_ms=self.busy_timeout_ms) as led:
            return led.approved_count()

    async def _attempt(self, sandbox_id: str, fn: Any) -> bool:
        """Run one closure step, retrying operational failures with backoff until the breaker opens."""
        while True:
            try:
                await asyncio.to_thread(fn)
                self._record_success(sandbox_id)
                return True
            except db.StorageError as exc:
                failures = self._record_failure(sandbox_id, f"{type(exc).__name__}: {exc}")
                if failures >= self.breaker_failures:
                    return False
                await asyncio.sleep(self.drain_backoff_ms * 2 ** (failures - 1) / 1000)

    # ---- breaker --------------------------------------------------------------------------------------------------

    def _record_failure(self, sandbox_id: str, error: str) -> int:
        with self._write() as c:
            c.execute(
                "UPDATE breaker SET failures = failures + 1, last_error = ? WHERE sandbox_id = ?", (error, sandbox_id)
            )
            failures = int(c.execute("SELECT failures FROM breaker WHERE sandbox_id = ?", (sandbox_id,)).fetchone()[0])
            if failures >= self.breaker_failures:
                c.execute(
                    "UPDATE breaker SET opened_at = ? WHERE sandbox_id = ? AND opened_at IS NULL",
                    (utc_now(), sandbox_id),
                )
                c.execute("UPDATE sandbox SET status = 'breaker_open' WHERE sandbox_id = ?", (sandbox_id,))
        if failures >= self.breaker_failures:
            self.alarm("breaker_open", sandbox_id, error)
        return failures

    def _record_success(self, sandbox_id: str) -> None:
        with self._write() as c:
            c.execute("UPDATE breaker SET failures = 0 WHERE sandbox_id = ? AND opened_at IS NULL", (sandbox_id,))

    async def retry_breaker(self, sandbox_id: str) -> None:
        """One half-open attempt for a sandbox whose breaker opened: rerun its closure or its pending drain."""
        sandbox = self.sandbox(sandbox_id)
        if sandbox is None or sandbox.status != "breaker_open":
            return
        g = sandbox.active_generation
        row = self.generation(sandbox_id, g)
        with self._write() as c:
            c.execute(
                "UPDATE breaker SET failures = ?, opened_at = NULL WHERE sandbox_id = ?",
                (self.breaker_failures - 1, sandbox_id),
            )
            new_status = "closing" if row is not None and row.closure_id is not None else "open"
            c.execute("UPDATE sandbox SET status = ? WHERE sandbox_id = ?", (new_status, sandbox_id))
        if row is not None and row.closure_id is not None:
            self._start_closure(sandbox_id, g)

    # ---- demo leases and worker controls ------------------------------------------------------------------------

    async def start_demo(
        self, sandbox: Sandbox, *, source: tuple[str, str] = ("local", "local"), now: str | None = None
    ) -> tuple[Lease, Child | None]:
        """Grant a finite crash-demo lease and start its dedicated worker.

        With no free demo slot the lease is queued (the worker is ``None``) and started when a slot frees.
        ``source`` holds keyed hashes of the visitor's address and prefix, never the raw address.
        """
        now = now or utc_now()
        g = await self.admit_mutation(sandbox, now=now)
        current = self.lease(sandbox.sandbox_id)
        if current is not None and current.state == "queued":
            return current, None
        if current is not None and current.state == "active" and current.deadline > now:
            raise LeaseRefused("lease_already_active")
        lease_id = f"ls-{secrets.token_hex(6)}"
        try:
            child: Child | None = await self.supervisor.spawn(
                sandbox.sandbox_id, g, "demo", self.ledger_path(sandbox.sandbox_id, g)
            )
        except SlotsFull:
            child = None
        with self._write() as c:
            c.execute(
                "UPDATE demo_lease SET state = 'ended', ended_at = ?"
                " WHERE sandbox_id = ? AND state IN ('queued', 'active')",
                (now, sandbox.sandbox_id),
            )
            c.execute(
                "INSERT INTO demo_lease (lease_id, sandbox_id, generation, source_address, source_prefix, state,"
                " deadline, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    lease_id,
                    sandbox.sandbox_id,
                    g,
                    source[0],
                    source[1],
                    "active" if child else "queued",
                    _plus(now, self.lease_s),
                    now,
                ),
            )
        lease = self.lease(sandbox.sandbox_id)
        assert lease is not None
        return lease, child

    async def on_worker_exit(self, child: Child, exit_: WorkerExit) -> None:
        """Supervisor callback: a freed demo slot goes to the oldest queued lease."""
        if child.kind == "demo":
            await self.promote_queued()

    async def promote_queued(self, *, now: str | None = None) -> int:
        now = now or utc_now()
        started = 0
        with db.read(self.conn):
            queued = self.conn.execute(
                "SELECT l.lease_id, l.sandbox_id, l.generation FROM demo_lease l JOIN sandbox s"
                " ON s.sandbox_id = l.sandbox_id WHERE l.state = 'queued' AND s.status = 'open'"
                " AND s.active_generation = l.generation ORDER BY l.created_at, l.rowid"
            ).fetchall()
        for lease_id, sandbox_id, g in queued:
            try:
                await self.supervisor.spawn(sandbox_id, g, "demo", self.ledger_path(sandbox_id, g))
            except SlotsFull:
                break
            with self._write() as c:
                c.execute(
                    "UPDATE demo_lease SET state = 'active', deadline = ? WHERE lease_id = ? AND state = 'queued'",
                    (_plus(now, self.lease_s), lease_id),
                )
            started += 1
        return started

    def _active_lease(self, sandbox: Sandbox, now: str) -> Lease:
        lease = self.lease(sandbox.sandbox_id)
        if lease is None or lease.state != "active":
            raise LeaseRefused("no_active_lease")
        if lease.deadline <= now:
            raise LeaseRefused("lease_expired")
        if lease.generation != sandbox.active_generation:
            raise LeaseRefused("stale_generation")
        return lease

    async def kill(self, sandbox: Sandbox, *, now: str | None = None) -> WorkerExit:
        """The visitor's kill: SIGKILL this sandbox's demo worker. Refused without a live owned worker (N1, N4)."""
        now = now or utc_now()
        self.check_admission(sandbox, now)
        lease = self._active_lease(sandbox, now)
        return await self.supervisor.kill(
            sandbox.sandbox_id, lease.generation, kind="demo", why="killed by the visitor"
        )

    async def restart(self, sandbox: Sandbox, *, now: str | None = None) -> Child:
        """Start a fresh demo worker under the same lease. The lease's deadline does not move."""
        now = now or utc_now()
        self.check_admission(sandbox, now)
        lease = self._active_lease(sandbox, now)
        if self.supervisor.live(sandbox.sandbox_id, lease.generation, "demo") is not None:
            raise LeaseRefused("worker_already_running")
        return await self.supervisor.spawn(
            sandbox.sandbox_id, lease.generation, "demo", self.ledger_path(sandbox.sandbox_id, lease.generation)
        )

    def wake(self, sandbox: Sandbox) -> None:
        self.supervisor.wake(sandbox.sandbox_id, sandbox.active_generation)

    def _end_lease(self, sandbox_id: str, state: str) -> None:
        with self._write() as c:
            c.execute(
                "UPDATE demo_lease SET state = ?, ended_at = ? WHERE sandbox_id = ? AND state IN ('queued', 'active')",
                (state, utc_now(), sandbox_id),
            )

    # ---- tick: expiry, leases and retention --------------------------------------------------------------------------

    async def tick(self, *, now: str | None = None) -> dict[str, int]:
        """The timer's tick (D8): expire sandboxes and leases past their deadlines, retry open breakers once."""
        now = now or utc_now()
        done = {"expired_sandboxes": 0, "expired_leases": 0, "breaker_retries": 0}
        for s in self.sandboxes():
            if s.status in ("open", "closing") and s.visitor_deadline <= now:
                await self.request_closure(s.sandbox_id, "expiry", now=now)
                done["expired_sandboxes"] += 1
            lease = self.lease(s.sandbox_id)
            if lease is not None and lease.state == "active" and lease.deadline <= now:
                if self.supervisor.live(s.sandbox_id, lease.generation, "demo") is not None:
                    with contextlib.suppress(NoLiveWorker):
                        await self.supervisor.kill(s.sandbox_id, lease.generation, kind="demo", why="lease expired")
                self._end_lease(s.sandbox_id, "expired")
                done["expired_leases"] += 1
            if s.status == "breaker_open":
                await self.retry_breaker(s.sandbox_id)
                done["breaker_retries"] += 1
        return done

    # ---- restart reconciliation ----------------------------------------------------------------------------------

    async def reconcile(self) -> list[str]:
        """Before admitting work after a start: finish or resume every interrupted step; never pick fresh state."""
        problems: list[str] = []
        with self._write() as c:
            # Workers from the previous coordinator were killed with it (KillMode=control-group); their leases end.
            c.execute(
                "UPDATE demo_lease SET state = 'ended', ended_at = ? WHERE state IN ('queued', 'active')", (utc_now(),)
            )
        for s in self.sandboxes():
            g = s.active_generation
            if g > 1:
                prev = self.generation(s.sandbox_id, g - 1)
                if prev is None or prev.file_state not in ("drained", "purged"):
                    problems.append(f"{s.sandbox_id}: pointer at {g} but generation {g - 1} is not drained")
                    self._quarantine(s.sandbox_id, problems[-1])
                    continue
            row = self.generation(s.sandbox_id, g)
            if row is None:
                continue  # advanced pointer, file not yet created: created lazily on the next admitted request
            path = self.ledger_path(s.sandbox_id, g)
            if row.file_state == "creating":
                await self._materialize(s.sandbox_id, g, utc_now())
                continue
            if row.file_state in ("ready", "closed") and not path.exists():
                problems.append(f"{s.sandbox_id}: generation {g} is {row.file_state} but its file is missing")
                self._quarantine(s.sandbox_id, problems[-1])
                continue
            if row.closure_id is not None:
                self._start_closure(s.sandbox_id, g)
            elif row.file_state == "ready" and await asyncio.to_thread(self._approved, path) > 0:
                # Accepted work stays executable: settle it in a recovery slot.
                self.closures[s.sandbox_id] = asyncio.get_running_loop().create_task(
                    self._recover_open(s.sandbox_id, g, path)
                )
        return problems

    async def _recover_open(self, sandbox_id: str, g: int, path: Path) -> None:
        await self._drain(sandbox_id, g, path)

    def _quarantine(self, sandbox_id: str, detail: str) -> None:
        with self._write() as c:
            c.execute("UPDATE sandbox SET status = 'breaker_open' WHERE sandbox_id = ?", (sandbox_id,))
            c.execute(
                "UPDATE breaker SET opened_at = COALESCE(opened_at, ?), last_error = ? WHERE sandbox_id = ?",
                (utc_now(), detail, sandbox_id),
            )
        self.alarm("reconcile_inconsistent", sandbox_id, detail)

    async def stop(self) -> None:
        for task in self.closures.values():
            task.cancel()
        await asyncio.gather(*self.closures.values(), return_exceptions=True)
        await self.supervisor.shutdown()
        self.close()
