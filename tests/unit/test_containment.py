"""Worker cgroup leaves, against a cgroup-like directory tree (real cgroupfs is Linux with Delegate=yes)."""

from pathlib import Path

from approval_gate import config
from approval_gate.containment import Containment


def tree(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "cgroup"
    base = root / "system.slice/field.slice/field-durable-approval-gate.service"
    base.mkdir(parents=True)
    (base / "cgroup.subtree_control").write_text("")
    (base / "cgroup.controllers").write_text("cpu io memory pids\n")
    (base / "cgroup.procs").write_text("")
    proc_self = tmp_path / "self-cgroup"
    proc_self.write_text("0::/system.slice/field.slice/field-durable-approval-gate.service\n")
    proc = tmp_path / "proc"
    return root, proc_self, proc


def test_detects_a_delegated_subtree_and_builds_leaves(tmp_path: Path) -> None:
    root, proc_self, proc = tree(tmp_path)
    c = Containment.detect(root, proc_self)
    assert c.available
    c.proc = proc
    c.setup()
    assert (c.base / "coordinator/cgroup.procs").read_text().isdigit()  # type: ignore[operator]
    assert (c.base / "cgroup.subtree_control").read_text() == "+memory +pids"  # type: ignore[operator]
    (proc / "4242").mkdir(parents=True)
    c.place(4242, "abc")
    leaf = c.base / "w-abc"  # type: ignore[operator]
    assert (leaf / "cgroup.procs").read_text() == "4242"
    assert (leaf / "memory.max").read_text() == str(config.WORKER_MEMORY_MAX.value * 1024 * 1024)
    assert (proc / "4242/oom_score_adj").read_text() == str(config.WORKER_OOM_SCORE_ADJ.value)
    for name in ("cgroup.procs", "memory.max", "pids.max"):
        (leaf / name).unlink()  # cgroupfs files vanish with the leaf; a plain directory needs this
    c.remove("abc")
    assert not leaf.exists()


def test_redetects_from_inside_the_coordinator_leaf(tmp_path: Path) -> None:
    root, proc_self, _ = tree(tmp_path)
    proc_self.write_text("0::/system.slice/field.slice/field-durable-approval-gate.service/coordinator\n")
    c = Containment.detect(root, proc_self)
    assert c.base is not None and c.base.name == "field-durable-approval-gate.service"


def test_without_delegation_it_reports_itself_unavailable(tmp_path: Path) -> None:
    root, proc_self, _ = tree(tmp_path)
    (root / "system.slice/field.slice/field-durable-approval-gate.service/cgroup.subtree_control").unlink()
    c = Containment.detect(root, proc_self)
    assert not c.available and "delegated" in (c.reason or "")
    c.place(1, "x")  # a no-op, never an error
    assert not Containment.detect(root, tmp_path / "missing").available
    v1 = tmp_path / "v1"
    v1.write_text("12:memory:/x\n")
    assert "v2" in (Containment.detect(root, v1).reason or "")


def test_a_controller_that_isnt_delegated_makes_it_unavailable(tmp_path: Path) -> None:
    root, proc_self, _ = tree(tmp_path)
    base = root / "system.slice/field.slice/field-durable-approval-gate.service"
    (base / "cgroup.controllers").write_text("cpu io memory\n")
    c = Containment.detect(root, proc_self)
    assert not c.available and "pids" in (c.reason or "")
    (base / "cgroup.controllers").unlink()
    assert not Containment.detect(root, proc_self).available


def test_a_setup_that_fails_leaves_it_unavailable_instead_of_stopping(tmp_path: Path) -> None:
    root, proc_self, _ = tree(tmp_path)
    c = Containment.detect(root, proc_self)
    assert c.available
    (c.base / "coordinator").write_text("not a directory")  # type: ignore[operator]
    c.setup()
    assert not c.available and (c.reason or "").startswith("setup failed")
    assert str(tmp_path) not in (c.reason or "")  # health never shows a host path
