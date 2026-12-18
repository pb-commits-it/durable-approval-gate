"""An in-process stand-in for the supervisor, for testing the coordinator's logic on any system.

It starts no processes and has no pidfds; "workers" are tasks in this event loop that call the same
``Ledger.settle_next``. Real process control is tested only by the Linux kill-test matrix (tests/killtest).
"""

from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from approval_gate.ledger import Ledger, utc_now
from approval_gate.supervisor import Kind, NoLiveWorker, Slots, SupervisorError, WorkerExit

_pids = itertools.count(700_000)


@dataclass
class FakeChild:
    sandbox_id: str
    generation: int
    kind: Kind
    instance_id: str
    pid: int
    start_ticks: int
    worker_run_id: int
    ledger_path: Path
    exited: asyncio.Future[WorkerExit]
    task: asyncio.Task[None] | None = None
    why: str = "exited"
    started_at: str = field(default_factory=utc_now)
    settled: list[str] = field(default_factory=list)


class InProcessSupervisor:
    def __init__(self, *, demo_slots: int = 4, recovery_slots: int = 2, spawn_delay_s: float = 0.0) -> None:
        self.spawn_delay_s = spawn_delay_s
        """Yield to the loop for this long inside ``spawn``, before the child is registered, as the real
        supervisor does while it starts the process and records it. Races between requests show up only then."""
        self._spawning: set[tuple[str, int, Kind]] = set()
        self.on_exit: Any = None
        self._tasks: set[asyncio.Task[None]] = set()
        self.slots = Slots(demo_slots, recovery_slots)
        self.registry: dict[tuple[str, int, Kind], FakeChild] = {}
        self.failing: set[str] = set()  # sandboxes whose drain workers exit 75
        self.spawned: list[FakeChild] = []

    def starting(self, sandbox_id: str, generation: int, kind: Kind = "demo") -> bool:
        return (sandbox_id, generation, kind) in self._spawning

    def live(self, sandbox_id: str, generation: int, kind: Kind = "demo") -> Any:
        return self.registry.get((sandbox_id, generation, kind))

    async def spawn(self, sandbox_id: str, generation: int, kind: Kind, ledger_path: Path) -> Any:
        key = (sandbox_id, generation, kind)
        if key in self.registry or key in self._spawning:
            raise SupervisorError(f"a {kind} worker already runs or is starting for {sandbox_id}")
        self.slots.acquire(kind)
        self._spawning.add(key)
        try:
            if self.spawn_delay_s:
                await asyncio.sleep(self.spawn_delay_s)
            return self._start(sandbox_id, generation, kind, ledger_path)
        except BaseException:
            self.slots.release(kind)
            raise
        finally:
            self._spawning.discard(key)

    def _start(self, sandbox_id: str, generation: int, kind: Kind, ledger_path: Path) -> Any:
        key = (sandbox_id, generation, kind)
        pid = next(_pids)
        with Ledger.open(ledger_path) as led:
            run_id = led.record_worker_start(
                instance_id=f"{'w' if kind == 'demo' else 'd'}-{pid}", pid=pid, start_ticks=pid, now=utc_now()
            )
        child = FakeChild(
            sandbox_id,
            generation,
            kind,
            f"{'w' if kind == 'demo' else 'd'}-{pid}",
            pid,
            pid,
            run_id,
            ledger_path,
            asyncio.get_running_loop().create_future(),
        )
        self.registry[key] = child
        self.spawned.append(child)
        if kind == "drain":
            child.task = asyncio.get_running_loop().create_task(self._drain(child))
        else:
            self._settle(child)
        return child

    def _settle(self, child: FakeChild) -> None:
        with Ledger.open(child.ledger_path) as led:
            while (s := led.settle_next(worker_run_id=child.worker_run_id, now=utc_now())) is not None:
                child.settled.append(s.action_id)

    async def _drain(self, child: FakeChild) -> None:
        await asyncio.sleep(0)
        if child.sandbox_id in self.failing:
            self._finish(child, None, 75)
            return
        self._settle(child)
        self._finish(child, None, 0)

    def _finish(self, child: FakeChild, sig: int | None, code: int | None) -> WorkerExit:
        exit_ = WorkerExit(
            child.worker_run_id, child.instance_id, child.pid, child.start_ticks, sig, code, child.why, utc_now()
        )
        with Ledger.open(child.ledger_path) as led:
            led.record_worker_exit(
                child.worker_run_id, exit_signal=sig, exit_code=code, now=exit_.observed_at, why=child.why
            )
        del self.registry[(child.sandbox_id, child.generation, child.kind)]
        self.slots.release(child.kind)
        child.exited.set_result(exit_)
        if self.on_exit is not None:
            task = asyncio.get_running_loop().create_task(self.on_exit(child, exit_))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return exit_

    async def kill(self, sandbox_id: str, generation: int, *, kind: Kind = "demo", why: str) -> WorkerExit:
        child = self.registry.get((sandbox_id, generation, kind))
        if child is None:
            raise NoLiveWorker("none")
        child.why = why
        return self._finish(child, 9, None)

    async def wait_exit(self, child: Any, timeout_ms: int | None = None) -> WorkerExit:
        result: WorkerExit = await asyncio.shield(child.exited)  # as the real supervisor: never cancel the exit
        return result

    def wake(self, sandbox_id: str, generation: int) -> None:
        child = self.registry.get((sandbox_id, generation, "demo"))
        if child is not None:
            self._settle(child)

    async def shutdown(self) -> None:
        """As the real supervisor stops: no exit callbacks while stopping, and every exit task awaited."""
        self.on_exit = None
        for child in list(self.registry.values()):
            if child.kind == "demo":
                self._finish(child, 9, None)
            elif child.task is not None:
                await child.task
        await asyncio.gather(*list(self._tasks), return_exceptions=True)
