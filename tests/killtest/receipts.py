"""``approval-gate.killtest.v1`` receipts: raw observations from one kill-test run, written as JSON.

The proof page recomputes every number from these files and keeps failed runs. A receipt records where it ran:
the runtime report, the kernel, the filesystem type under the test's state directory, the commit, the head commit
of the change under test, and the CI run with its event and ref (or ``null`` with the reason when it isn't a CI run).

On a ``pull_request`` run, ``GITHUB_SHA`` (``commit``) is GitHub's temporary merge preview, which never becomes part
of the repository's history; ``head_commit`` is the pull request's head, which the workflow passes in as
``KILLTEST_HEAD_COMMIT``. On a ``push`` run the two are the same commit. ADR 0016 records both optional fields.
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from approval_gate import runtime
from approval_gate.ledger import utc_now

SCHEMA = "approval-gate.killtest.v1"
ROOT = Path(__file__).resolve().parents[2]


def filesystem_type(path: Path, info: Path = Path("/proc/self/mountinfo"), *, resolve: bool = True) -> str | None:
    """The filesystem type of the mount holding ``path``, from /proc/self/mountinfo (Linux)."""
    if not info.exists():
        return None
    target = str(path.resolve() if resolve else path)
    best, fstype = "", None
    for line in info.read_text().splitlines():
        left, _, right = line.partition(" - ")
        mount_point = left.split()[4]
        if (target == mount_point or target.startswith(mount_point.rstrip("/") + "/")) and len(mount_point) >= len(
            best
        ):
            best, fstype = mount_point, right.split()[0]
    return fstype


def commit() -> str | None:
    if sha := os.environ.get("GITHUB_SHA"):
        return sha
    try:
        return subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def head_commit() -> str | None:
    """The head of the change under test: ``KILLTEST_HEAD_COMMIT`` in CI, the checkout's HEAD outside CI.

    ``None`` in a CI run that didn't pass it, because ``GITHUB_SHA`` alone may be a merge preview.
    """
    if sha := os.environ.get("KILLTEST_HEAD_COMMIT"):
        return sha
    if os.environ.get("GITHUB_SHA"):
        return None
    return commit()


def ci_run() -> dict[str, Any]:
    run_id = os.environ.get("GITHUB_RUN_ID")
    if not run_id:
        return {"url": None, "reason": "not a CI run"}
    server, repo = os.environ.get("GITHUB_SERVER_URL", ""), os.environ.get("GITHUB_REPOSITORY", "")
    return {
        "url": f"{server}/{repo}/actions/runs/{run_id}",
        "attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
        "workflow": os.environ.get("GITHUB_WORKFLOW"),
        "job": os.environ.get("GITHUB_JOB"),
        "event": os.environ.get("GITHUB_EVENT_NAME"),
        "ref": os.environ.get("GITHUB_REF"),
    }


@dataclass
class Receipt:
    case: str
    title: str
    expected: str  # "settled", "refused" or "incomplete": what a correct system does in this case
    state_dir: Path
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started_at: str = field(default_factory=utc_now)
    observations: list[dict[str, Any]] = field(default_factory=list)
    acknowledged: list[str] = field(default_factory=list)
    invariant_violations: list[str] = field(default_factory=list)

    def observe(self, what: str, **data: Any) -> None:
        self.observations.append({"at": utc_now(), "what": what, **data})

    def to_json(self, outcome: str, error: str | None) -> dict[str, Any]:
        rep = runtime.report()
        environment: dict[str, Any] = {
            "runtime": {**asdict(rep), "pidfd_available": rep.pidfd_available},
            "kernel": platform.release(),
            "machine": platform.machine(),
            "filesystem": filesystem_type(self.state_dir),
            "commit": commit(),
            "ci": ci_run(),
        }
        if (head := head_commit()) is not None:
            environment["head_commit"] = head
        return {
            "schema": SCHEMA,
            "case": self.case,
            "title": self.title,
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": utc_now(),
            "expected": self.expected,
            "outcome": outcome,
            "error": error,
            "environment": environment,
            "acknowledged": self.acknowledged,
            "invariant_violations": self.invariant_violations,
            "observations": self.observations,
        }

    def write(self, outcome: str, error: str | None) -> Path | None:
        out = os.environ.get("KILLTEST_RECEIPTS")
        if not out:
            return None
        directory = Path(out)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.case}-{self.run_id}.json"
        path.write_text(json.dumps(self.to_json(outcome, error), indent=2, sort_keys=True) + "\n")
        return path
