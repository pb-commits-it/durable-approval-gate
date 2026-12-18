"""Supervisor rules that hold on any system. Real pidfd signalling and reaping run in tests/killtest (Linux)."""

from __future__ import annotations

import ast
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
