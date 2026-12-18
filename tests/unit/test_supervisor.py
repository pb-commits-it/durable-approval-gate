"""Supervisor rules that hold on any system. Real pidfd signalling and reaping run in tests/killtest (Linux)."""

from __future__ import annotations

import ast
import asyncio
import os
import signal
import sys
from pathlib import Path

import pytest

from approval_gate import procinfo, supervisor
from approval_gate.coordinator import Coordinator
from approval_gate.supervisor import NoLiveWorker, PidfdUnavailable, Slots, SlotsFull, Supervisor
from tests.helpers import new_ledger

SRC = Path(supervisor.__file__).parent


def test_recovery_slots_stay_free_when_demo_slots_are_full() -> None:
    slots = Slots(demo=1, recovery=1)
    slots.acquire("demo")
    with pytest.raises(SlotsFull):
        slots.acquire("demo")
    slots.acquire("drain")  # recovery capacity is counted apart
    with pytest.raises(SlotsFull):
        slots.acquire("drain")
    slots.release("demo")
    with pytest.raises(supervisor.SupervisorError):
        slots.release("demo")
    with pytest.raises(ValueError):
        Slots(demo=1, recovery=0)


def without_pidfd(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("pidfd_open", "P_PIDFD"):
        monkeypatch.delattr(os, name, raising=False)
    monkeypatch.delattr(signal, "pidfd_send_signal", raising=False)


def test_pidfd_check_refuses_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    without_pidfd(monkeypatch)
    with pytest.raises(PidfdUnavailable):
        procinfo.require_pidfd()


async def test_spawn_without_pidfd_is_refused_and_starts_nothing(  # N3
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    without_pidfd(monkeypatch)
    launched: list[object] = []
    monkeypatch.setattr(supervisor, "launch", lambda *a: launched.append(a))
    sup = Supervisor()
    with pytest.raises(PidfdUnavailable):
        await sup.spawn("sbx", 1, "demo", tmp_path / "x.db")
    assert launched == [] and sup.slots.used == {"demo": 0, "drain": 0} and sup.registry == {}


async def test_kill_without_pidfd_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:  # N3
    without_pidfd(monkeypatch)
    with pytest.raises(PidfdUnavailable):
        await Supervisor().kill("sbx", 1, why="test")


async def test_kill_with_no_live_worker_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:  # N1
    monkeypatch.setattr(procinfo, "require_pidfd", lambda: None)
    with pytest.raises(NoLiveWorker):
        await Supervisor().kill("sbx", 1, why="test")


def test_launch_closes_descriptors_the_parent_holds(tmp_path: Path) -> None:
    led = new_ledger(tmp_path)  # this process now holds SQLite descriptors (database, WAL and shared memory)
    led.approved_count()
    held = set(procinfo.open_fds()) - {0, 1, 2}
    assert len(held) >= 3
    report = tmp_path / "fds.txt"
    code = (
        "import os; base='/proc/self/fd' if os.path.isdir('/proc/self/fd') else '/dev/fd';"
        f"names=os.listdir(base); open({str(report)!r},'w').write(' '.join(names))"
    )
    p = supervisor.launch([sys.executable, "-c", code], {"PATH": os.environ.get("PATH", "")})
    assert p.stdin is not None
    p.stdin.close()
    assert p.wait() == 0
    child = sorted(int(n) for n in report.read_text().split())
    # stdin, stdout, stderr and the listing's own directory descriptor; nothing the parent held.
    assert len(child) <= 4, child
    led.close()


def test_a_worker_starts_its_own_session(tmp_path: Path) -> None:
    """A terminal's Ctrl-C goes to its foreground process group; a worker must not be in it."""
    report = tmp_path / "sid.txt"
    code = f"import os; open({str(report)!r},'w').write(f'{{os.getsid(0)}} {{os.getpgid(0)}} {{os.getpid()}}')"
    p = supervisor.launch([sys.executable, "-c", code], {"PATH": os.environ.get("PATH", "")})
    assert p.stdin is not None
    p.stdin.close()
    assert p.wait() == 0
    sid, pgid, pid = (int(x) for x in report.read_text().split())
    assert sid == pgid == pid and sid != os.getsid(0)


def test_nothing_installs_a_reaping_sigchld_handler(tmp_path: Path) -> None:
    Supervisor()
    Coordinator(tmp_path, supervisor=Supervisor())
    assert signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL


FORBIDDEN_CALLS = {
    ("os", "waitpid"),
    ("os", "wait"),
    ("os", "wait3"),
    ("os", "wait4"),
    ("os", "kill"),
    ("os", "killpg"),
    ("asyncio", "create_subprocess_exec"),
    ("asyncio", "create_subprocess_shell"),
}


FORBIDDEN_IMPORTS = {"kill", "killpg", "waitpid", "wait", "wait3", "wait4"}
FORBIDDEN_SUBPROCESS = {"run", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}


def test_no_pid_based_signal_or_reap_anywhere_in_the_service() -> None:
    """D5: the only signal path is pidfd_send_signal and the only reap is waitid(P_PIDFD)."""
    found: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "os":
                for alias in node.names:
                    if alias.name in FORBIDDEN_IMPORTS:
                        found.append(f"{path.name}:{node.lineno} from os import {alias.name}")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                owner, attr = node.func.value, node.func.attr
                if attr in ("wait", "poll", "communicate"):
                    found.append(f"{path.name}:{node.lineno} .{attr}()")
                if isinstance(owner, ast.Name) and owner.id == "subprocess" and attr in FORBIDDEN_SUBPROCESS:
                    found.append(f"{path.name}:{node.lineno} subprocess.{attr}")
                if isinstance(owner, ast.Name) and owner.id == "os" and attr == "waitid":
                    first = node.args[0] if node.args else None
                    if not (isinstance(first, ast.Attribute) and first.attr == "P_PIDFD"):
                        found.append(f"{path.name}:{node.lineno} os.waitid without P_PIDFD")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                owner = node.func.value
                if isinstance(owner, ast.Name) and (owner.id, node.func.attr) in FORBIDDEN_CALLS:
                    found.append(f"{path.name}:{node.lineno} {owner.id}.{node.func.attr}")
                # coordinator.kill and supervisor.kill are the pidfd path itself; anything else named .kill isn't.
                via_supervisor = (isinstance(owner, ast.Attribute) and owner.attr in ("supervisor", "coordinator")) or (
                    isinstance(owner, ast.Name) and owner.id in ("supervisor", "coordinator")
                )
                if node.func.attr in ("send_signal", "terminate") or (node.func.attr == "kill" and not via_supervisor):
                    found.append(f"{path.name}:{node.lineno} .{node.func.attr}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "signal"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "signal"
            ):
                found.append(f"{path.name}:{node.lineno} signal.signal")
    assert found == []


def test_start_ticks_parsing_handles_odd_command_names(tmp_path: Path) -> None:
    stat = "4242 (a (b) c) S 1 4242 4242 0 -1 4194560 300 0 0 0 1 2 0 0 20 0 1 0 987654 12345 67 18446744073709551615"
    (tmp_path / "4242").mkdir()
    (tmp_path / "4242" / "stat").write_text(stat)
    assert procinfo.start_ticks(4242, proc=tmp_path) == 987654


def dummy_child(key: tuple[str, int, str], loop: asyncio.AbstractEventLoop) -> supervisor.Child:
    return supervisor.Child(
        sandbox_id=key[0],
        generation=key[1],
        kind=key[2],  # type: ignore[arg-type]
        instance_id="w-x",
        pid=1,
        start_ticks=1,
        pidfd=-1,
        worker_run_id=1,
        ledger_path=Path("x"),
        popen=None,  # type: ignore[arg-type]
        exited=loop.create_future(),
        reaped=True,
    )


async def test_a_second_spawn_of_the_same_key_is_refused_while_the_first_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(procinfo, "require_pidfd", lambda: None)
    sup = Supervisor(demo_slots=4)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_spawn(*args: object) -> object:
        started.set()
        await release.wait()
        raise RuntimeError("stop here")

    monkeypatch.setattr(sup, "_spawn", slow_spawn)
    first = asyncio.create_task(sup.spawn("s", 1, "demo", Path("x")))
    await started.wait()
    assert sup.starting("s", 1, "demo")
    with pytest.raises(supervisor.SupervisorError, match="starting"):
        await sup.spawn("s", 1, "demo", Path("x"))
    release.set()
    with pytest.raises(RuntimeError):
        await first
    assert not sup.starting("s", 1, "demo") and sup.slots.used["demo"] == 0


async def test_finish_never_unregisters_another_child(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = Supervisor()
    monkeypatch.setattr(Supervisor, "_record_exit", staticmethod(lambda child, exit_: None))
    loop = asyncio.get_running_loop()
    old, new = dummy_child(("s", 1, "demo"), loop), dummy_child(("s", 1, "demo"), loop)
    sup.slots.acquire("demo")
    sup.slots.acquire("demo")
    sup.registry[("s", 1, "demo")] = new
    await sup._finish(old, 9, None)
    assert sup.registry[("s", 1, "demo")] is new and old.exited.done()


async def test_no_exit_callback_runs_while_stopping(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def on_exit(child: object, exit_: object) -> None:
        calls.append("called")

    sup = Supervisor(on_exit=on_exit)
    monkeypatch.setattr(Supervisor, "_record_exit", staticmethod(lambda child, exit_: None))
    loop = asyncio.get_running_loop()
    child = dummy_child(("s", 1, "demo"), loop)
    sup.slots.acquire("demo")
    sup.registry[("s", 1, "demo")] = child
    sup._stopping = True
    await sup._finish(child, 9, None)
    assert calls == []
    monkeypatch.setattr(procinfo, "require_pidfd", lambda: None)
    with pytest.raises(supervisor.SupervisorError, match="stopping"):
        await sup.spawn("s", 2, "demo", Path("x"))


async def test_a_failed_exit_record_still_releases_the_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    from approval_gate import db

    def boom(child: object, exit_: object) -> None:
        raise db.StorageError("disk full")

    sup = Supervisor()
    monkeypatch.setattr(Supervisor, "_record_exit", staticmethod(boom))
    loop = asyncio.get_running_loop()
    child = dummy_child(("s", 1, "demo"), loop)
    sup.slots.acquire("demo")
    sup.registry[("s", 1, "demo")] = child
    await sup._finish(child, 9, None)
    assert sup.slots.used["demo"] == 0 and child.exited.done() and not sup.registry
