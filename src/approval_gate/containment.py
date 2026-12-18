"""Per-worker cgroup leaves under the service's delegated cgroup (architecture §2, "Beyond the ADRs" item 1; ADR 005).

With ``Delegate=yes`` systemd hands the service its own cgroup v2 subtree. The coordinator then:

1. moves itself into a ``coordinator`` leaf (cgroup v2 allows processes only in leaves once controllers are on);
2. turns on the ``memory`` and ``pids`` controllers for the subtree;
3. puts each worker in its own leaf (``w-<instance>``) with its own ``memory.max`` and ``pids.max``, before the
   worker is handed its start line, and removes the leaf after the worker is reaped;
4. raises each worker's ``oom_score_adj`` above the coordinator's, so an OOM kill prefers a worker.

These are containment preferences, not a guarantee of which process the kernel kills. Where there is no delegated
subtree (a development machine, a CI runner), containment reports itself unavailable and health says so; it is not a
signalling path, so its absence changes nothing about D5. Limits and the OOM preference are to be measured.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import config


@dataclass
class Containment:
    base: Path | None
    reason: str | None = None
    proc: Path = Path("/proc")

    @property
    def available(self) -> bool:
        return self.base is not None

    @classmethod
    def detect(
        cls, cgroup_root: Path = Path("/sys/fs/cgroup"), proc_self: Path = Path("/proc/self/cgroup")
    ) -> Containment:
        try:
            lines = proc_self.read_text().splitlines()
        except OSError:
            return cls(None, "no /proc/self/cgroup (not Linux)")
        v2 = [ln for ln in lines if ln.startswith("0::")]
        if not v2:
            return cls(None, "not a cgroup v2 hierarchy")
        rel = v2[0][3:].lstrip("/")
        own = cgroup_root / rel
        base = own.parent if own.name == "coordinator" else own
        control = base / "cgroup.subtree_control"
        if not (control.exists() and os.access(control, os.W_OK) and os.access(base, os.W_OK)):
            return cls(None, "the service's cgroup is not delegated (Delegate=yes)")
        try:
            controllers = set((base / "cgroup.controllers").read_text().split())
        except OSError:
            return cls(None, "the service's cgroup lists no controllers")
        missing = sorted({"memory", "pids"} - controllers)
        if missing:
            return cls(None, f"not delegated to the service: the {' and '.join(missing)} controller")
        return cls(base)

    def setup(self) -> None:
        """Move this process into the coordinator leaf and enable the subtree's controllers.

        If that fails, containment becomes unavailable (and health says so) instead of stopping the service:
        it is a preference, not a signalling path. The reason names no host path.
        """
        if self.base is None:
            return
        try:
            leaf = self.base / "coordinator"
            leaf.mkdir(exist_ok=True)
            (leaf / "cgroup.procs").write_text(str(os.getpid()))
            (self.base / "cgroup.subtree_control").write_text("+memory +pids")
        except OSError as exc:
            self.base, self.reason = None, f"setup failed: {exc.strerror or type(exc).__name__}"

    def place(self, pid: int, instance: str) -> None:
        """Put a freshly spawned worker in its own leaf, with its limits and OOM preference."""
        if self.base is None:
            return
        leaf = self.base / f"w-{instance}"
        leaf.mkdir(exist_ok=False)
        (leaf / "memory.max").write_text(str(config.WORKER_MEMORY_MAX.value * 1024 * 1024))
        (leaf / "pids.max").write_text(str(config.WORKER_TASKS_MAX.value))
        (leaf / "cgroup.procs").write_text(str(pid))
        (self.proc / str(pid) / "oom_score_adj").write_text(str(config.WORKER_OOM_SCORE_ADJ.value))

    def remove(self, instance: str) -> None:
        """Remove a reaped worker's leaf. An empty cgroup is removed with rmdir."""
        if self.base is None:
            return
        leaf = self.base / f"w-{instance}"
        if leaf.exists():
            leaf.rmdir()
