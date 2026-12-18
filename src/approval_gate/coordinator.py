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
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol

from . import config, db
from .ledger import Ledger, utc_now
from .seed import CLIENT_A, SeedData
from .supervisor import Child, Kind, NoLiveWorker, PidfdUnavailable, SlotsFull, SupervisorError, WorkerExit

Status = Literal["open", "closing", "inactive", "breaker_open", "quarantined"]


class AdmissionRefused(Exception):
    """This sandbox can't take new work right now; ``reason`` says why (the API maps it to a status code)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class LeaseRefused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ProofRequired(Exception):
    """Occupancy is at or above the proof-of-work watermark and the request carried no valid proof."""


class BudgetSpent(Exception):
    """A bounded resource (live sandboxes, generations per sandbox) is used up; the API answers 429."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SupervisorLike(Protocol):
    async def spawn(self, sandbox_id: str, generation: int, kind: Kind, ledger_path: Path) -> Child: ...

    async def kill(self, sandbox_id: str, generation: int, *, kind: Kind = "demo", why: str) -> WorkerExit: ...

    async def wait_exit(self, child: Child, timeout_ms: int | None = None) -> WorkerExit: ...

    def live(self, sandbox_id: str, generation: int, kind: Kind = "demo") -> Child | None: ...

    def starting(self, sandbox_id: str, generation: int, kind: Kind = "demo") -> bool: ...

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
        workers_available: bool = True,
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
        self.workers_available = workers_available
        """False where pidfd is missing (macOS): no worker starts, and nothing pretends one could."""
        self.alarms: list[dict[str, str]] = []
        self.closures: dict[str, asyncio.Task[None]] = {}
        self.recoveries: dict[str, asyncio.Task[None]] = {}
        self._creations: dict[tuple[str, int], asyncio.Task[None]] = {}
        self._lease_lock = asyncio.Lock()
        """Held while a lease is granted or promoted, so two requests never take the same slot or budget."""
        self._drains: dict[tuple[str, int], tuple[asyncio.Lock, list[int]]] = {}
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
            # A second request while the first is still creating generation 1 waits for it (or finishes an
            # interrupted creation), so nobody sees a half-made file or the seed's approvals unsettled.
            row = self.generation(existing.sandbox_id, existing.active_generation)
            if (existing.sandbox_id, existing.active_generation) in self._creations or (
                row is not None and row.file_state == "creating"
            ):
                await self._materialize(existing.sandbox_id, existing.active_generation, now)
            return self.fresh(existing), False
        # Per source, sandboxes are bounded by the session budgets: one sandbox per session, ever.
        with db.read(self.conn):
            live = self.conn.execute("SELECT COUNT(*) FROM sandbox WHERE status != 'inactive'").fetchone()[0]
        if live >= config.SANDBOXES_LIVE.value:
            raise BudgetSpent("sandbox_budget")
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
        """Finish creating a generation file and settle its seed; safe to repeat after an interruption.

        Concurrent callers share one creation and all return once it is done. A caller that goes away doesn't
        cancel it.
        """
        key = (sandbox_id, generation)
        task = self._creations.get(key)
        if task is None or task.done():
            task = asyncio.get_running_loop().create_task(self._create_generation(sandbox_id, generation, now))
            self._creations[key] = task

            def forget(t: asyncio.Task[None], key: tuple[str, int] = key) -> None:
                if self._creations.get(key) is t:
                    del self._creations[key]

            task.add_done_callback(forget)
        await asyncio.shield(task)

    async def materialized(self, sandbox_id: str, generation: int) -> Path | None:
        """The generation's file for readers: once a creation in progress has finished, and only if the file was
        fully created and still exists. Never starts a creation (no GET creates anything)."""
        task = self._creations.get((sandbox_id, generation))
        if task is not None and not task.done():
            with contextlib.suppress(Exception):
                await asyncio.shield(task)
        row = self.generation(sandbox_id, generation)
        if row is None or row.file_state == "creating":
            return None
        path = self.ledger_path(sandbox_id, generation)
        return path if path.exists() else None

    async def _create_generation(self, sandbox_id: str, generation: int, now: str) -> None:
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
        # The seed's policy approvals settle before the caller sees the new generation, so every reader sees
        # the same settled state (none settle where no worker can start).
        if self.workers_available:
            await self._drain(sandbox_id, generation, path)

    def fresh(self, sandbox: Sandbox | str) -> Sandbox:
        """The sandbox as committed now. Every decision reads this, never a caller's earlier snapshot."""
        sandbox_id = sandbox if isinstance(sandbox, str) else sandbox.sandbox_id
        current = self.sandbox(sandbox_id)
        if current is None:
            raise AdmissionRefused("no_sandbox")
        return current

    def check_admission(self, sandbox: Sandbox, now: str | None = None) -> Sandbox:
        now = now or utc_now()
        current = self.fresh(sandbox)
        if current.status in ("breaker_open", "quarantined", "closing"):
            raise AdmissionRefused(current.status)
        if current.status == "inactive" or now >= current.visitor_deadline:
            raise AdmissionRefused("expired")
        return current

    async def admit_mutation(self, sandbox: Sandbox, *, now: str | None = None) -> int:
        """Check admission, then make sure the active generation's file exists (lazy creation). Returns g."""
        now = now or utc_now()
        current = self.check_admission(sandbox, now)
        g = current.active_generation
        row = self.generation(current.sandbox_id, g)
        if row is None:
            with self._write() as c:
                c.execute(
                    "INSERT OR IGNORE INTO generation (sandbox_id, generation, file_state, created_at)"
                    " VALUES (?, ?, 'creating', ?)",
                    (current.sandbox_id, g, now),
                )
            row = self.generation(current.sandbox_id, g)
            assert row is not None
        if row.file_state == "creating" or (current.sandbox_id, g) in self._creations:
            await self._materialize(current.sandbox_id, g, now)
            # The seed's drain may have opened the breaker, or a closure may have begun, while it was created.
            current = self.check_admission(current, utc_now())
            if current.active_generation != g:
                raise AdmissionRefused("closing")
            row = self.generation(current.sandbox_id, g)
            assert row is not None
        if row.file_state != "ready":
            raise AdmissionRefused("closing")
        return g

    # ---- closure --------------------------------------------------------------------------------------------------

    async def request_closure(self, sandbox_id: str, reason: str, *, now: str | None = None) -> str:
        """Record the closure intent for the active generation and start (or rejoin) the closure."""
        now = now or utc_now()
        sandbox = self.fresh(sandbox_id)
        if sandbox.status == "quarantined":
            raise AdmissionRefused("quarantined")
        if reason == "reset" and sandbox.active_generation >= config.GENERATIONS_PER_SANDBOX.value:
            raise BudgetSpent("generation_budget")
        g = sandbox.active_generation
        row = self.generation(sandbox_id, g)
        if row is None:
            # The pointer moved on and nothing was admitted to g since: there's no file to close or drain.
            if reason != "reset":
                with self._write() as c:
                    c.execute("UPDATE sandbox SET status = 'inactive' WHERE sandbox_id = ?", (sandbox_id,))
            return "nothing-to-close"
        if row.file_state == "creating":
            await self._materialize(sandbox_id, g, now)  # finish creating it; then it closes like any other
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

    def _start_recovery(self, sandbox_id: str, generation: int) -> None:
        """Settle accepted work outside a crash demo in a recovery slot (ADR 001: approvals always settle)."""
        if not self.workers_available:
            return
        task = self.recoveries.get(sandbox_id)
        if task is None or task.done():
            path = self.ledger_path(sandbox_id, generation)
            self.recoveries[sandbox_id] = asyncio.get_running_loop().create_task(
                self._recover_open(sandbox_id, generation, path)
            )

    def _recover_if_open(self, sandbox_id: str, generation: int) -> None:
        after = self.sandbox(sandbox_id)
        if after is not None and after.status == "open":
            self._start_recovery(sandbox_id, generation)

    async def wait_closure(self, sandbox_id: str) -> None:
        for tasks in (self.recoveries, self.closures):
            task = tasks.get(sandbox_id)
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
        await self.promote_queued()  # its demo slot is free for the next queued lease

        # Step 3: drain every Approved action to a terminal receipt.
        row = self.generation(sandbox_id, g)
        assert row is not None
        if row.file_state == "closed" and not await self._drain(sandbox_id, g, path):
            return

        # Step 4: checkpoint and truncate the WAL; a busy result is reported and retried, never bypassed.
        if row.file_state == "closed":
            while True:
                try:
                    done = await asyncio.to_thread(self._checkpoint, path)
                except db.StorageError as exc:
                    if not await self._failed(sandbox_id, f"checkpoint: {type(exc).__name__}: {exc}"):
                        return
                    continue
                if done:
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
                    " WHERE sandbox_id = ? AND active_generation = ? AND status != 'quarantined'",
                    (g + 1, sandbox_id, g),
                )
            else:
                c.execute(
                    "UPDATE sandbox SET status = 'inactive' WHERE sandbox_id = ? AND status != 'quarantined'",
                    (sandbox_id,),
                )
            c.execute("UPDATE breaker SET failures = 0, opened_at = NULL WHERE sandbox_id = ?", (sandbox_id,))

    def _checkpoint(self, path: Path) -> bool:
        with Ledger.open(path, busy_timeout_ms=self.busy_timeout_ms) as led:
            return led.checkpoint_truncate().complete

    def _breaker_open(self, sandbox_id: str) -> bool:
        return int(self.breaker(sandbox_id)["failures"]) >= self.breaker_failures

    async def _failed(self, sandbox_id: str, error: str) -> bool:
        """Count one operational failure and back off. False once the sandbox's breaker has opened."""
        failures = self._record_failure(sandbox_id, error)
        if failures >= self.breaker_failures:
            return False
        await asyncio.sleep(self.drain_backoff_ms * 2 ** (failures - 1) / 1000)
        return True

    @contextlib.asynccontextmanager
    async def _one_drain(self, sandbox_id: str, g: int) -> AsyncIterator[None]:
        """At most one drain loop per (sandbox, generation) at a time.

        A recovery and a closure can both drain the same generation. Run side by side, each could pass the breaker
        check while the other recorded the failure that opened it, and start one more worker on an open breaker
        (architecture section 4: the sandbox yields its retry slot). The second loop waits here instead, and then
        sees the breaker, or nothing left to drain, at the top of its own loop.
        """
        key = (sandbox_id, g)
        lock, users = self._drains.setdefault(key, (asyncio.Lock(), [0]))
        users[0] += 1
        try:
            async with lock:
                yield
        finally:
            users[0] -= 1
            if users[0] == 0:
                del self._drains[key]

    async def _drain(self, sandbox_id: str, g: int, path: Path) -> bool:
        """Run recovery workers until no Approved action is left. False if the sandbox's breaker opened.

        Only one drain loop runs per (sandbox, generation) (``_one_drain``).

        Every operational failure on the way (an unreadable file, a failed spawn, a worker exiting non-zero, no
        pidfd on this system) counts toward that sandbox's breaker only, and never writes a conflict receipt.

        A worker's ``exited`` future belongs to the supervisor, so it is only ever awaited through ``shield``: when
        ``stop`` cancels this task, the cancellation must not cancel that future, which the supervisor's shutdown
        still waits on and later resolves when it reaps the worker.
        """
        async with self._one_drain(sandbox_id, g):
            return await self._drain_loop(sandbox_id, g, path)

    async def _drain_loop(self, sandbox_id: str, g: int, path: Path) -> bool:
        while True:
            if self._breaker_open(sandbox_id):
                return False
            try:
                pending = await asyncio.to_thread(self._approved, path)
            except db.StorageError as exc:
                if not await self._failed(sandbox_id, f"read: {type(exc).__name__}: {exc}"):
                    return False
                continue
            if pending == 0:
                return True
            if not self.workers_available:
                # Not a drain failure, so not a breaker count: approved actions wait, Approved, for a worker.
                self.alarm("worker_control_unavailable", sandbox_id, "no pidfd here: approved actions wait")
                return False
            running = self.supervisor.live(sandbox_id, g, "drain")
            if running is not None:  # another drain of this generation is already at work
                await asyncio.shield(running.exited)
                continue
            if self.supervisor.starting(sandbox_id, g, "drain"):  # one is being started; wait for it
                await asyncio.sleep(self.drain_backoff_ms / 1000)
                continue
            if self._breaker_open(sandbox_id):
                # Re-checked after the awaits above (a demo worker's failure also counts): with the breaker open,
                # no worker is started; spawn takes its slot before its first await, so nothing slips in between.
                return False
            try:
                child = await self.supervisor.spawn(sandbox_id, g, "drain", path)
            except (SlotsFull, SupervisorError):
                await asyncio.sleep(self.drain_backoff_ms / 1000)  # no free slot, or a drain just started
                continue
            except PidfdUnavailable as exc:
                # No fallback (D5): without pidfd no worker can drain. Accepted work stays Approved.
                self.alarm("worker_control_unavailable", sandbox_id, str(exc))
                if not await self._failed(sandbox_id, f"PidfdUnavailable: {exc}"):
                    return False
                continue
            except (db.StorageError, OSError) as exc:
                if not await self._failed(sandbox_id, f"spawn: {type(exc).__name__}: {exc}"):
                    return False
                continue
            exit_ = await asyncio.shield(child.exited)
            if exit_.code == 0:
                self._record_success(sandbox_id)
            elif not await self._failed(sandbox_id, f"drain worker exit {exit_.code} signal {exit_.signal}"):
                return False

    def _approved(self, path: Path) -> int:
        with Ledger.open(path, busy_timeout_ms=self.busy_timeout_ms) as led:
            return led.approved_count()

    async def _attempt(self, sandbox_id: str, fn: Any) -> bool:
        """Run one closure step, retrying operational failures with backoff until the breaker opens."""
        while True:
            if self._breaker_open(sandbox_id):
                return False
            try:
                await asyncio.to_thread(fn)
                self._record_success(sandbox_id)
                return True
            except db.StorageError as exc:
                if not await self._failed(sandbox_id, f"{type(exc).__name__}: {exc}"):
                    return False

    # ---- breaker --------------------------------------------------------------------------------------------------

    def _record_failure(self, sandbox_id: str, error: str) -> int:
        with self._write() as c:
            c.execute(
                "UPDATE breaker SET failures = failures + 1, last_error = ? WHERE sandbox_id = ?", (error, sandbox_id)
            )
            failures = int(c.execute("SELECT failures FROM breaker WHERE sandbox_id = ?", (sandbox_id,)).fetchone()[0])
            if failures >= self.breaker_failures:
                c.execute(
                    "UPDATE breaker SET opened_at = COALESCE(opened_at, ?) WHERE sandbox_id = ?",
                    (utc_now(), sandbox_id),
                )
                c.execute(
                    "UPDATE sandbox SET status = 'breaker_open' WHERE sandbox_id = ? AND status != 'quarantined'",
                    (sandbox_id,),
                )
        if failures >= self.breaker_failures:
            self.alarm("breaker_open", sandbox_id, error)
        return failures

    def _record_success(self, sandbox_id: str) -> None:
        with self._write() as c:
            c.execute("UPDATE breaker SET failures = 0 WHERE sandbox_id = ? AND opened_at IS NULL", (sandbox_id,))

    async def retry_breaker(self, sandbox_id: str) -> None:
        """One half-open attempt for a sandbox whose breaker opened: rerun its closure or its pending drain.

        Admission stays closed until that attempt succeeds; one more failure reopens the breaker. A quarantined
        sandbox (an inconsistency found at restart) is never retried here: it waits for a person.
        """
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
        if row is not None and row.closure_id is not None:
            self._start_closure(sandbox_id, g)
        elif row is not None and row.file_state == "ready":
            self._start_recovery(sandbox_id, g)

    async def _recover_open(self, sandbox_id: str, g: int, path: Path) -> None:
        if await self._drain(sandbox_id, g, path):
            with self._write() as c:
                c.execute(
                    "UPDATE sandbox SET status = 'open' WHERE sandbox_id = ? AND status = 'breaker_open'",
                    (sandbox_id,),
                )
                c.execute("UPDATE breaker SET failures = 0, opened_at = NULL WHERE sandbox_id = ?", (sandbox_id,))

    # ---- demo leases and worker controls ------------------------------------------------------------------------

    async def start_demo(
        self,
        sandbox: Sandbox,
        *,
        source: tuple[str, str] | None = None,
        proof_watermark: int | None = None,
        prove: Callable[[], bool] | None = None,
        now: str | None = None,
    ) -> tuple[Lease, Child | None]:
        """Grant a finite crash-demo lease and start its dedicated worker.

        Demo slots belong to leases: an active lease holds its slot until it ends, whether or not its worker is
        alive, so killing a worker frees nothing. With every slot held, or leases already waiting, the lease is
        queued (the worker is ``None``) and started, fairest first, when a lease ends. The checks and the new row
        are decided under one lock, so concurrent requests can't share a slot, a queue place or a budget.

        ``source`` holds keyed hashes of the visitor's address and prefix, never the raw address; the API always
        passes it, and the per-source budgets apply to it. Without one (a local caller) only the slots apply.
        At or above ``proof_watermark`` percent occupancy a new lease calls ``prove()``, which spends the request's
        proof of work and says whether it was valid (else ProofRequired). Nothing else calls it, so a repeat of a
        queued request, or a lease granted below the watermark, spends no proof.
        A repeat of a queued request returns that lease: nothing new, so no proof and no budget.
        An expired lease the tick hasn't ended yet is ended here; if this request then starts no worker (refused or
        queued), the approvals held in that lease's crash demo settle in a recovery slot, as the tick settles them.
        """
        g = await self.admit_mutation(sandbox, now=now)
        ended: int | None = None  # the generation of an expired lease this request ended
        child: Child | None = None
        try:
            async with self._lease_lock:
                # Everything about this sandbox's lease is read under the lock: a double click can't start two.
                now = now or utc_now()
                current = self.lease(sandbox.sandbox_id)
                if current is not None and current.state == "queued":
                    return current, None
                if current is not None and current.state == "active":
                    if current.deadline > now:
                        raise LeaseRefused("lease_already_active")
                    # Expired but not yet ended by the tick: its worker goes before a new lease starts one.
                    if self.supervisor.live(sandbox.sandbox_id, current.generation, "demo") is not None:
                        with contextlib.suppress(NoLiveWorker):
                            await self.supervisor.kill(
                                sandbox.sandbox_id, current.generation, kind="demo", why="lease expired"
                            )
                    self._end_lease(sandbox.sandbox_id, "expired")
                    ended = current.generation
                self._end_stale_queued(now)
                if source is not None:
                    self._check_lease_budgets(source, sandbox.sandbox_id, now)
                if (
                    proof_watermark is not None
                    and self.lease_occupancy(now) >= proof_watermark
                    and not (prove is not None and prove())
                ):
                    raise ProofRequired()
                waiting = self._open_leases("state = 'queued'", ())
                if waiting == 0 and self._leases_held(now) < self._demo_capacity():
                    try:
                        child = await self.supervisor.spawn(
                            sandbox.sandbox_id, g, "demo", self.ledger_path(sandbox.sandbox_id, g)
                        )
                    except SlotsFull:
                        child = None  # an ended lease's worker is still being reaped: wait in the queue
                if child is None and waiting >= config.LEASE_QUEUE_MAX.value:
                    raise LeaseRefused("queue_full")
                lease_id = f"ls-{secrets.token_hex(6)}"
                address, prefix = source or ("local", "local")
                with self._write() as c:
                    still = c.execute(
                        "SELECT 1 FROM sandbox WHERE sandbox_id = ? AND status = 'open' AND active_generation = ?",
                        (sandbox.sandbox_id, g),
                    ).fetchone()
                    if still:
                        c.execute(
                            "UPDATE demo_lease SET state = 'ended', ended_at = ?"
                            " WHERE sandbox_id = ? AND state IN ('queued', 'active')",
                            (now, sandbox.sandbox_id),
                        )
                        c.execute(
                            "INSERT INTO demo_lease (lease_id, sandbox_id, generation, source_address, source_prefix,"
                            " state, deadline, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                lease_id,
                                sandbox.sandbox_id,
                                g,
                                address,
                                prefix,
                                "active" if child else "queued",
                                _plus(now, self.lease_s),
                                now,
                            ),
                        )
        finally:
            if ended is not None and child is None:
                # No new worker will settle what that lease's crash demo held: a recovery slot does, as in the
                # tick (ADR 001: approvals always settle).
                self._recover_if_open(sandbox.sandbox_id, ended)
        if not still:
            # A closure won the race: the new worker must not outlive admission on g.
            if child is not None:
                with contextlib.suppress(NoLiveWorker):
                    await self.supervisor.kill(sandbox.sandbox_id, g, kind="demo", why="generation closing")
            raise AdmissionRefused("closing")
        lease = self.lease(sandbox.sandbox_id)
        assert lease is not None
        return lease, child

    def _demo_capacity(self) -> int:
        return int(getattr(getattr(self.supervisor, "slots", None), "capacity", {}).get("demo", 0))

    def _open_leases(self, where: str, params: tuple[Any, ...]) -> int:
        with db.read(self.conn):
            row = self.conn.execute(
                f"SELECT COUNT(*) FROM demo_lease WHERE state IN ('queued', 'active') AND {where}", params
            ).fetchone()
        return int(row[0])

    def _leases_held(self, now: str) -> int:
        """Leases holding a demo slot: active and unexpired, whether or not their worker is alive."""
        return self._open_leases("state = 'active' AND deadline > ?", (now,))

    def _end_stale_queued(self, now: str) -> int:
        """End queued leases whose sandbox no longer admits work on their generation (closing, breaker open,
        quarantined, inactive, or moved on), so they stop holding queue places and source budgets."""
        with self._write() as c:
            return int(
                c.execute(
                    "UPDATE demo_lease SET state = 'ended', ended_at = ? WHERE state = 'queued' AND NOT EXISTS"
                    " (SELECT 1 FROM sandbox s WHERE s.sandbox_id = demo_lease.sandbox_id AND s.status = 'open'"
                    " AND s.active_generation = demo_lease.generation)",
                    (now,),
                ).rowcount
            )

    def _check_lease_budgets(self, source: tuple[str, str], sandbox_id: str, now: str) -> None:
        """Per-source limits on other sandboxes' queued or unexpired leases, by keyed address and keyed prefix
        (never raw), so rotating cookies doesn't buy more crash-demo slots."""
        address, prefix = source
        others = "sandbox_id != ? AND (state = 'queued' OR deadline > ?)"
        if self._open_leases(f"source_address = ? AND {others}", (address, sandbox_id, now)) >= (
            config.LEASES_PER_ADDRESS.value
        ):
            raise LeaseRefused("address_lease_budget")
        if self._open_leases(f"source_prefix = ? AND {others}", (prefix, sandbox_id, now)) >= (
            config.LEASES_PER_PREFIX.value
        ):
            raise LeaseRefused("prefix_lease_budget")

    def lease_occupancy(self, now: str | None = None) -> int:
        """Held and queued leases as a percentage of the demo slots: what the proof-of-work watermark uses."""
        now = now or utc_now()
        taken = self._leases_held(now) + self._open_leases("state = 'queued'", ())
        return 100 * taken // max(1, self._demo_capacity())

    async def on_worker_exit(self, child: Child, exit_: WorkerExit) -> None:
        """Supervisor callback: count a demo worker's operational failure. A worker's exit frees no lease, but a
        queued lease that couldn't start while a worker was being reaped may start now."""
        if child.kind != "demo":
            return
        if exit_.signal is None and exit_.code not in (0, None):
            self._record_failure(child.sandbox_id, f"demo worker exit {exit_.code}")
        await self.promote_queued()

    async def promote_queued(self, *, now: str | None = None) -> int:
        """Start queued leases while leases hold fewer demo slots than there are, fairest first: the prefix with
        the fewest held leases, then the oldest request, chosen again after every start.

        Each lease is checked against its sandbox after the spawn, as ``start_demo`` does; one sandbox's failure
        doesn't hold up the others.
        """
        started = 0
        skipped: list[str] = []
        async with self._lease_lock:
            while True:
                at = now or utc_now()
                self._end_stale_queued(at)
                if self._leases_held(at) >= self._demo_capacity():
                    break
                skip = f" AND l.lease_id NOT IN ({', '.join('?' * len(skipped))})" if skipped else ""
                with db.read(self.conn):
                    row = self.conn.execute(
                        "SELECT l.lease_id, l.sandbox_id, l.generation FROM demo_lease l WHERE l.state = 'queued'"
                        + skip
                        + " ORDER BY (SELECT COUNT(*) FROM demo_lease a WHERE a.state = 'active' AND a.deadline > ?"
                        " AND a.source_prefix = l.source_prefix), l.created_at, l.rowid LIMIT 1",
                        (*skipped, at),
                    ).fetchone()
                if row is None:
                    break
                lease_id, sandbox_id, g = row
                try:
                    await self.supervisor.spawn(sandbox_id, g, "demo", self.ledger_path(sandbox_id, g))
                except SlotsFull:
                    break
                except (db.StorageError, OSError, PidfdUnavailable, SupervisorError) as exc:
                    self.alarm("promotion_failed", sandbox_id, f"{type(exc).__name__}: {exc}")
                    skipped.append(lease_id)
                    continue
                with self._write() as c:
                    updated = c.execute(
                        "UPDATE demo_lease SET state = 'active', deadline = ? WHERE lease_id = ? AND state = 'queued'"
                        " AND EXISTS (SELECT 1 FROM sandbox WHERE sandbox_id = ? AND status = 'open'"
                        " AND active_generation = ?)",
                        (_plus(at, self.lease_s), lease_id, sandbox_id, g),
                    ).rowcount
                if updated != 1:  # the lease ended or the sandbox began closing while the worker started
                    with contextlib.suppress(NoLiveWorker):
                        await self.supervisor.kill(sandbox_id, g, kind="demo", why="lease no longer queued")
                    skipped.append(lease_id)
                    continue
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
        current = self.check_admission(sandbox, now)
        lease = self._active_lease(current, now)
        return await self.supervisor.kill(
            current.sandbox_id, lease.generation, kind="demo", why="killed by the visitor"
        )

    async def restart(self, sandbox: Sandbox, *, now: str | None = None) -> Child:
        """Start a fresh demo worker under the same lease. The lease's deadline does not move."""
        now = now or utc_now()
        current = self.check_admission(sandbox, now)
        lease = self._active_lease(current, now)
        if self.supervisor.live(current.sandbox_id, lease.generation, "demo") is not None or self.supervisor.starting(
            current.sandbox_id, lease.generation, "demo"
        ):
            raise LeaseRefused("worker_already_running")
        if await asyncio.to_thread(self._demo_starts_since, current, lease) >= config.RESTARTS_PER_LEASE.value:
            raise LeaseRefused("restart_budget")
        try:
            child = await self.supervisor.spawn(
                current.sandbox_id, lease.generation, "demo", self.ledger_path(current.sandbox_id, lease.generation)
            )
        except SlotsFull:
            raise
        except SupervisorError as exc:  # another start of this worker won the race, or the service is stopping
            raise LeaseRefused("worker_already_running" if "already" in str(exc) else "stopping") from exc
        # A closure or the lease's expiry may have run while the worker started: it must not outlive either.
        after, held = self.sandbox(current.sandbox_id), self.lease(current.sandbox_id)
        reason = None
        if after is None or after.status != "open" or after.active_generation != lease.generation:
            reason = "closing"
        elif held is None or held.lease_id != lease.lease_id or held.state != "active" or held.deadline <= utc_now():
            reason = "lease_expired"
        if reason is not None:
            with contextlib.suppress(NoLiveWorker):
                await self.supervisor.kill(current.sandbox_id, lease.generation, kind="demo", why=reason)
            if reason == "closing":
                raise AdmissionRefused("closing")
            raise LeaseRefused("lease_expired")
        return child

    def _demo_starts_since(self, sandbox: Sandbox, lease: Lease) -> int:
        with Ledger.open(self.ledger_path(sandbox.sandbox_id, lease.generation)) as led, db.read(led.conn):
            row = led.conn.execute(
                "SELECT COUNT(*) FROM worker_run WHERE worker_instance_id LIKE 'w-%' AND started_at >= ?",
                (lease.created_at,),
            ).fetchone()
        return int(row[0])

    def wake(self, sandbox: Sandbox) -> None:
        """After an approval: wake the demo worker; with no active lease, settle in a recovery slot instead.

        During a crash demo whose worker the visitor killed, the approval is deliberately held until the restart.
        """
        current = self.fresh(sandbox)
        g = current.active_generation
        lease = self.lease(current.sandbox_id)
        if lease is not None and lease.state == "active" and lease.generation == g and lease.deadline > utc_now():
            self.supervisor.wake(current.sandbox_id, g)
        elif current.status == "open":
            self._start_recovery(current.sandbox_id, g)

    def _end_lease(self, sandbox_id: str, state: str) -> None:
        with self._write() as c:
            c.execute(
                "UPDATE demo_lease SET state = ?, ended_at = ? WHERE sandbox_id = ? AND state IN ('queued', 'active')",
                (state, utc_now(), sandbox_id),
            )

    # ---- tick: expiry, leases and breaker retries ------------------------------------------------------------------

    async def tick(self, *, now: str | None = None) -> dict[str, int]:
        """The timer's tick (D8): expire sandboxes and leases past their deadlines, retry open breakers once."""
        now = now or utc_now()
        done = {"expired_sandboxes": 0, "expired_leases": 0, "breaker_retries": 0, "purged_generations": 0}
        for s in self.sandboxes():
            if s.status == "open" and s.visitor_deadline <= now:
                await self.request_closure(s.sandbox_id, "expiry", now=now)
                done["expired_sandboxes"] += 1
            lease = self.lease(s.sandbox_id)
            if lease is not None and lease.state == "active" and lease.deadline <= now:
                if self.supervisor.live(s.sandbox_id, lease.generation, "demo") is not None:
                    with contextlib.suppress(NoLiveWorker):
                        await self.supervisor.kill(s.sandbox_id, lease.generation, kind="demo", why="lease expired")
                self._end_lease(s.sandbox_id, "expired")
                done["expired_leases"] += 1
                if self.fresh(s).status == "open":
                    self._start_recovery(s.sandbox_id, lease.generation)  # its held approvals still settle
            if s.status == "breaker_open":
                await self.retry_breaker(s.sandbox_id)
                done["breaker_retries"] += 1
        done["purged_generations"] = self._purge(now)  # on the loop's thread: it uses the coordinator's connection
        await self.promote_queued(now=now)  # slots freed by expired leases go to queued ones
        return done

    def _purge(self, now: str) -> int:
        """Remove drained generations whose receipt retention has passed. Never the active one, never unsettled."""
        with db.read(self.conn):
            rows = self.conn.execute(
                "SELECT g.sandbox_id, g.generation FROM generation g JOIN sandbox s ON s.sandbox_id = g.sandbox_id"
                " WHERE g.file_state = 'drained' AND g.retain_until <= ?"
                " AND (g.generation < s.active_generation OR s.status = 'inactive')",
                (now,),
            ).fetchall()
        purged = 0
        for sandbox_id, g in rows:
            path = self.ledger_path(sandbox_id, g)
            for suffix in ("-wal", "-shm", ""):
                Path(str(path) + suffix).unlink(missing_ok=True)
            with self._write() as c:
                c.execute(
                    "UPDATE generation SET file_state = 'purged' WHERE sandbox_id = ? AND generation = ?"
                    " AND file_state = 'drained'",
                    (sandbox_id, g),
                )
            purged += 1
        return purged

    # ---- restart reconciliation ----------------------------------------------------------------------------------

    async def reconcile(self) -> list[str]:
        """Before admitting work after a start: finish or resume every interrupted step; never pick fresh state.

        Each sandbox is checked against its own files. An inconsistency quarantines that sandbox only (no
        admission, an alarm, its files untouched); the others carry on.
        """
        problems: list[str] = []
        with self._write() as c:
            # Workers from the previous coordinator were killed with it (KillMode=control-group); their leases end.
            c.execute(
                "UPDATE demo_lease SET state = 'ended', ended_at = ? WHERE state IN ('queued', 'active')", (utc_now(),)
            )
        for s in self.sandboxes():
            if s.status == "quarantined":
                continue
            try:
                problem = await self._reconcile_one(s)
            except db.StorageError as exc:
                problem = f"{s.sandbox_id}: storage error during reconciliation: {type(exc).__name__}: {exc}"
            if problem is not None:
                problems.append(problem)
                self._quarantine(s.sandbox_id, problem)
        return problems

    async def _reconcile_one(self, s: Sandbox) -> str | None:
        g = s.active_generation
        if g > 1:
            prev = self.generation(s.sandbox_id, g - 1)
            if prev is None or prev.file_state not in ("drained", "purged"):
                return f"{s.sandbox_id}: pointer at {g} but generation {g - 1} is not drained"
            prev_path = self.ledger_path(s.sandbox_id, g - 1)
            if prev.file_state == "drained":
                if not prev_path.exists():
                    return f"{s.sandbox_id}: drained generation {g - 1} has no file before its retention ends"
                meta, approved = await asyncio.to_thread(self._ledger_state, prev_path)
                if not meta.admission_closed or approved:
                    return f"{s.sandbox_id}: generation {g - 1} is recorded drained but its file disagrees"
        row = self.generation(s.sandbox_id, g)
        if row is None:
            if g == 1 or s.status == "closing":
                return f"{s.sandbox_id}: generation {g} has no record"
            return None  # advanced pointer, file not yet created: created lazily on the next admitted request
        path = self.ledger_path(s.sandbox_id, g)
        if row.file_state == "creating":
            await self._materialize(s.sandbox_id, g, utc_now())
            row = self.generation(s.sandbox_id, g)
            assert row is not None
        if row.file_state in ("ready", "closed", "drained") and not path.exists():
            return f"{s.sandbox_id}: generation {g} is {row.file_state} but its file is missing"
        if row.file_state == "purged":
            return f"{s.sandbox_id}: the active generation {g} is recorded purged"
        meta, approved = await asyncio.to_thread(self._ledger_state, path)
        if (meta.sandbox_id, meta.generation) != (s.sandbox_id, g):
            return f"{s.sandbox_id}: generation {g}'s file belongs to another sandbox or generation"
        if row.file_state in ("closed", "drained") and not meta.admission_closed:
            return f"{s.sandbox_id}: generation {g} is recorded {row.file_state} but its file is still open"
        if row.file_state == "drained" and approved:
            return f"{s.sandbox_id}: generation {g} is recorded drained but has Approved actions"
        if row.file_state == "ready" and meta.admission_closed and row.closure_id is None:
            return f"{s.sandbox_id}: generation {g}'s file is closed with no recorded closure intent"
        if row.closure_id is not None:
            if meta.closure_id not in (None, row.closure_id):
                return f"{s.sandbox_id}: generation {g}'s file names another closure"
            self._start_closure(s.sandbox_id, g)
        elif row.file_state == "ready" and approved > 0:
            self._start_recovery(s.sandbox_id, g)  # accepted work stays executable: settle it now
        return None

    def _ledger_state(self, path: Path) -> tuple[Any, int]:
        with Ledger.open(path, busy_timeout_ms=self.busy_timeout_ms) as led:
            return led.meta(), led.approved_count()

    def _quarantine(self, sandbox_id: str, detail: str) -> None:
        """Close one sandbox's admission for good after an inconsistency. Only a person clears it."""
        with self._write() as c:
            c.execute("UPDATE sandbox SET status = 'quarantined' WHERE sandbox_id = ?", (sandbox_id,))
            c.execute(
                "UPDATE breaker SET opened_at = COALESCE(opened_at, ?), last_error = ? WHERE sandbox_id = ?",
                (utc_now(), detail, sandbox_id),
            )
        self.alarm("reconcile_inconsistent", sandbox_id, detail)

    async def stop(self) -> None:
        tasks = [*self.closures.values(), *self.recoveries.values(), *self._creations.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.supervisor.shutdown()
        self.close()
