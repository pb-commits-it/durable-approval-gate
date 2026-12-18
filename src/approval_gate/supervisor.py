"""The worker supervisor: pidfd spawn, signal and reap, with no PID fallback (D5; platform ADR 001).

The coordinator's supervisor is the only thing that spawns, signals or reaps workers, and it owns the registry.

- **Spawn:** ``subprocess.Popen`` with ``close_fds=True`` execs a fresh interpreter. The supervisor then opens a
  pidfd for that exact child, reads its start ticks, records the ``worker_run`` row, and only then hands the row
  id to the worker on stdin.
- **Signal:** only ``signal.pidfd_send_signal(pidfd, SIGKILL)``. A kill names no process: callers pass the
  sandbox and generation, and the registry resolves the worker.
- **Reap:** the event loop watches the pidfd; when it becomes readable, ``os.waitid(os.P_PIDFD, pidfd,
  os.WEXITED)`` reaps exactly that child. The supervisor records signal or exit code, closes the pidfd, and only
  then releases the slot.
- **No fallback:** nothing calls ``waitpid(-1)`` or installs a ``SIGCHLD`` handler, and workers don't go through
  asyncio's subprocess helpers, which would reap them. Where pidfd is missing, spawn and kill raise
  :class:`PidfdUnavailable` (N3). After a pidfd reap the ``Popen`` object is marked finished so that
  ``subprocess`` never polls that pid itself later.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import signal
import subprocess
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from . import config, db, procinfo
from .containment import Containment
from .ledger import Ledger, utc_now
from .procinfo import PidfdUnavailable

Kind = Literal["demo", "drain"]

__all__ = [
    "Child",
    "ExitNotObserved",
    "NoLiveWorker",
    "PidfdUnavailable",
    "Slots",
    "SlotsFull",
    "Supervisor",
    "WorkerExit",
]


class SupervisorError(RuntimeError):
    pass


class NoLiveWorker(SupervisorError):
    """There is no live worker owned by this sandbox and generation (N1). The demo shows as incomplete."""


class ExitNotObserved(SupervisorError):
    """A kill was sent but the exit wasn't observed in time (N2). Never reported as success; the slot stays held."""


class SlotsFull(SupervisorError):
    """No slot of the requested kind is free."""


@dataclass(frozen=True)
class WorkerExit:
    worker_run_id: int
    instance_id: str
    pid: int
    start_ticks: int
    signal: int | None
    code: int | None
    why: str
    observed_at: str

    @property
    def killed(self) -> bool:
        return self.signal == signal.SIGKILL


@dataclass
class Child:
    sandbox_id: str
    generation: int
    kind: Kind
    instance_id: str
    pid: int
    start_ticks: int
    pidfd: int
    worker_run_id: int
    ledger_path: Path
    popen: subprocess.Popen[bytes]
    exited: asyncio.Future[WorkerExit]
    why: str = "exited"
    started_at: str = field(default_factory=utc_now)
    reaped: bool = False
    """Set the moment the exit is reaped; from then on the pidfd is closed and this child is never signalled."""


class Slots:
    """Demo and recovery slots, counted apart so demo leases can never take the recovery slots."""

    def __init__(self, demo: int, recovery: int) -> None:
        if demo < 0 or recovery < 1:
            raise ValueError("at least one recovery slot is required")
        self.capacity = {"demo": demo, "drain": recovery}
        self.used = {"demo": 0, "drain": 0}

    def acquire(self, kind: Kind) -> None:
        if self.used[kind] >= self.capacity[kind]:
            raise SlotsFull(f"no free {kind} slot")
        self.used[kind] += 1

    def release(self, kind: Kind) -> None:
        if self.used[kind] <= 0:
            raise SupervisorError(f"released a {kind} slot that wasn't held")
        self.used[kind] -= 1

    def free(self, kind: Kind) -> int:
        return self.capacity[kind] - self.used[kind]


OnExit = Callable[[Child, WorkerExit], Awaitable[None]]


def launch(argv: Sequence[str], env: dict[str, str]) -> subprocess.Popen[bytes]:
    """Exec a fresh worker: stdin is the handshake pipe, stdout is discarded, stderr is the service's journal,
    and every other descriptor is closed (``close_fds=True``), so no SQLite or listener descriptor is inherited.

    The worker starts its own session, so a terminal's Ctrl-C never reaches it: only the supervisor signals it."""
    return subprocess.Popen(
        list(argv),
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        close_fds=True,
        env=env,
        start_new_session=True,
    )


class Supervisor:
    def __init__(
        self,
        *,
        demo_slots: int = config.DEMO_SLOTS.value,
        recovery_slots: int = config.RECOVERY_SLOTS.value,
        exit_timeout_ms: int = config.EXIT_OBSERVE_TIMEOUT.value,
        worker_argv: Sequence[str] = (sys.executable, "-m", "approval_gate.worker"),
        worker_env: dict[str, str] | None = None,
        on_exit: OnExit | None = None,
        containment: Containment | None = None,
    ) -> None:
        self.slots = Slots(demo_slots, recovery_slots)
        self.exit_timeout_ms = exit_timeout_ms
        self.worker_argv = tuple(worker_argv)
        self.worker_env = worker_env
        self.on_exit = on_exit
        self.containment = containment or Containment(None, "not configured")
        self.registry: dict[tuple[str, int, Kind], Child] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._spawning: set[tuple[str, int, Kind]] = set()
        self._stopping = False

    # ---- queries ----------------------------------------------------------------------------------------------

    def live(self, sandbox_id: str, generation: int, kind: Kind = "demo") -> Child | None:
        child = self.registry.get((sandbox_id, generation, kind))
        return None if child is None or child.reaped else child

    def starting(self, sandbox_id: str, generation: int, kind: Kind = "demo") -> bool:
        """True while a spawn for this key is between its slot and its registration."""
        return (sandbox_id, generation, kind) in self._spawning

    def children(self) -> list[Child]:
        return list(self.registry.values())

    # ---- spawn ------------------------------------------------------------------------------------------------

    async def spawn(self, sandbox_id: str, generation: int, kind: Kind, ledger_path: Path) -> Child:
        procinfo.require_pidfd()
        if self._stopping:
            raise SupervisorError("the supervisor is stopping")
        key = (sandbox_id, generation, kind)
        if key in self.registry or key in self._spawning:
            raise SupervisorError(
                f"a {kind} worker already runs or is starting for {sandbox_id} generation {generation}"
            )
        self._spawning.add(key)  # reserved before any await, so a concurrent spawn of the same key is refused
        try:
            self.slots.acquire(kind)
            try:
                return await self._spawn(sandbox_id, generation, kind, ledger_path)
            except BaseException:
                if key not in self.registry:
                    self.slots.release(kind)
                raise
        finally:
            self._spawning.discard(key)

    async def _spawn(self, sandbox_id: str, generation: int, kind: Kind, ledger_path: Path) -> Child:
        instance_id = f"{'w' if kind == 'demo' else 'd'}-{secrets.token_hex(4)}"
        argv = [*self.worker_argv, "--ledger", str(ledger_path), "--instance", instance_id, "--mode", kind]
        env = self.worker_env if self.worker_env is not None else {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        popen = launch(argv, env)
        try:
            pidfd = os.pidfd_open(popen.pid)
        except OSError:
            # Without a pidfd this child may never be signalled (D5). Closing stdin makes it exit before it does
            # any work; it is reaped through the direct child handle, which belongs to this exact child.
            assert popen.stdin is not None
            popen.stdin.close()
            await asyncio.to_thread(popen.wait)
            raise
        try:
            self.containment.place(popen.pid, instance_id)  # before the worker gets its start line
            ticks = procinfo.start_ticks(popen.pid)
            run_id = await asyncio.to_thread(self._record_start, ledger_path, instance_id, popen.pid, ticks)
        except BaseException:
            await asyncio.to_thread(self._abort, popen, pidfd)
            try:
                self.containment.remove(instance_id)
            except OSError as exc:  # never hide the error that stopped the start
                print(f"cgroup leaf of {instance_id} not removed: {exc}", file=sys.stderr)
            raise
        loop = asyncio.get_running_loop()
        child = Child(
            sandbox_id=sandbox_id,
            generation=generation,
            kind=kind,
            instance_id=instance_id,
            pid=popen.pid,
            start_ticks=ticks,
            pidfd=pidfd,
            worker_run_id=run_id,
            ledger_path=ledger_path,
            popen=popen,
            exited=loop.create_future(),
        )
        self.registry[(sandbox_id, generation, kind)] = child
        loop.add_reader(pidfd, self._on_readable, child)
        self._send(child, f"{run_id}\n")
        return child

    @staticmethod
    def _abort(popen: subprocess.Popen[bytes], pidfd: int) -> None:
        """Undo a spawn that failed before the handshake: kill and reap that exact child through its pidfd."""
        if popen.stdin is not None:
            popen.stdin.close()
        with contextlib.suppress(ProcessLookupError):  # already exited: it is still reaped below
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
        info = os.waitid(os.P_PIDFD, pidfd, os.WEXITED)  # blocking: this exact child is dead or dying
        assert info is not None  # without WNOHANG, waitid returns only after the exit
        popen.returncode = -info.si_status if info.si_code in (os.CLD_KILLED, os.CLD_DUMPED) else info.si_status
        os.close(pidfd)

    @staticmethod
    def _record_start(path: Path, instance_id: str, pid: int, ticks: int) -> int:
        with Ledger.open(path) as led:
            return led.record_worker_start(instance_id=instance_id, pid=pid, start_ticks=ticks, now=utc_now())

    @staticmethod
    def _send(child: Child, line: str) -> None:
        stdin = child.popen.stdin
        if stdin is None or stdin.closed:
            return
        try:
            stdin.write(line.encode())
            stdin.flush()
        except (BrokenPipeError, ValueError):
            pass  # the worker has gone; its exit arrives through the pidfd

    def wake(self, sandbox_id: str, generation: int) -> None:
        """Tell a running demo worker that something was approved. A hint only: the worker also polls."""
        child = self.live(sandbox_id, generation, "demo")
        if child is not None:
            self._send(child, "wake\n")

    # ---- reap -------------------------------------------------------------------------------------------------

    def _on_readable(self, child: Child) -> None:
        loop = asyncio.get_running_loop()
        loop.remove_reader(child.pidfd)
        info = os.waitid(os.P_PIDFD, child.pidfd, os.WEXITED | os.WNOHANG)
        if info is None:  # not ready after all; keep watching
            loop.add_reader(child.pidfd, self._on_readable, child)
            return
        killed = info.si_code in (os.CLD_KILLED, os.CLD_DUMPED)
        sig = info.si_status if killed else None
        code = info.si_status if info.si_code == os.CLD_EXITED else None
        child.popen.returncode = -sig if sig is not None else code
        if child.popen.stdin is not None:
            child.popen.stdin.close()
        child.reaped = True  # before the close: nothing may signal this pidfd number again
        fd, child.pidfd = child.pidfd, -1
        os.close(fd)
        task = loop.create_task(self._finish(child, sig, code))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _finish(self, child: Child, sig: int | None, code: int | None) -> None:
        exit_ = WorkerExit(
            worker_run_id=child.worker_run_id,
            instance_id=child.instance_id,
            pid=child.pid,
            start_ticks=child.start_ticks,
            signal=sig,
            code=code,
            why=child.why,
            observed_at=utc_now(),
        )
        try:
            await asyncio.to_thread(self._record_exit, child, exit_)
        except db.StorageError as exc:  # the exit was still observed and reaped; only its record failed
            print(f"exit of {child.instance_id} not recorded: {exc}", file=sys.stderr)
        finally:
            try:
                self.containment.remove(child.instance_id)  # the reaped worker's cgroup leaf
            except OSError as exc:
                print(f"cgroup leaf of {child.instance_id} not removed: {exc}", file=sys.stderr)
            # The slot is released only after the reap above and the attempt to record the exit.
            key = (child.sandbox_id, child.generation, child.kind)
            if self.registry.get(key) is child:
                del self.registry[key]
            self.slots.release(child.kind)
            if not child.exited.done():
                child.exited.set_result(exit_)
        if self.on_exit is not None and not self._stopping:
            try:
                await self.on_exit(child, exit_)
            except Exception as exc:
                print(f"exit callback for {child.instance_id} failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    @staticmethod
    def _record_exit(child: Child, exit_: WorkerExit) -> None:
        with Ledger.open(child.ledger_path) as led:
            led.record_worker_exit(
                child.worker_run_id,
                exit_signal=exit_.signal,
                exit_code=exit_.code,
                now=exit_.observed_at,
                why=exit_.why,
            )

    # ---- signal -----------------------------------------------------------------------------------------------

    async def kill(self, sandbox_id: str, generation: int, *, kind: Kind = "demo", why: str) -> WorkerExit:
        """SIGKILL this generation's worker through its pidfd and wait until its exit is observed and reaped."""
        procinfo.require_pidfd()
        child = self.live(sandbox_id, generation, kind)
        if child is None or child.exited.done():
            raise NoLiveWorker(f"no live {kind} worker for {sandbox_id} generation {generation}")
        child.why = why
        self._signal(child)
        return await self.wait_exit(child)

    @staticmethod
    def _signal(child: Child) -> None:
        if child.reaped:
            return
        with contextlib.suppress(ProcessLookupError):  # exited on its own; reaped through the same pidfd
            signal.pidfd_send_signal(child.pidfd, signal.SIGKILL)

    async def wait_exit(self, child: Child, timeout_ms: int | None = None) -> WorkerExit:
        timeout = (timeout_ms if timeout_ms is not None else self.exit_timeout_ms) / 1000
        try:
            return await asyncio.wait_for(asyncio.shield(child.exited), timeout)
        except TimeoutError as exc:
            raise ExitNotObserved(f"exit of {child.instance_id} not observed within {timeout:.1f} s") from exc

    async def shutdown(self) -> None:
        """Kill and reap every child (coordinator stop). Each exit is still observed through its pidfd.

        While stopping, nothing new is spawned and exit callbacks don't run (they could start new workers).
        """
        self._stopping = True
        for child in list(self.registry.values()):
            if not child.exited.done():
                child.why = "coordinator stopping"
                self._signal(child)
        timeout = max(self.exit_timeout_ms, config.EXIT_OBSERVE_TIMEOUT.value)
        for child in list(self.registry.values()):
            await self.wait_exit(child, timeout)
        await asyncio.gather(*list(self._tasks), return_exceptions=True)
