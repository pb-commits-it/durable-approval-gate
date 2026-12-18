"""Fail if a built wheel carries test-only code: the kill tests' pause points must never ship (architecture §8).

Usage: ``python -m tools.check_release dist/*.whl``. Exits 1 naming each problem; 0 when clean.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

FORBIDDEN_PATHS = ("tests/", "killtest", "paused_worker", "conftest")
FORBIDDEN_TEXT = (b"KILLTEST_", b"apply.before_commit", b"apply.after_commit", b"apply.before_begin")


def check(wheel: Path) -> list[str]:
    if not wheel.is_file():
        return [f"{wheel}: not a file"]
    problems: list[str] = []
    with zipfile.ZipFile(wheel) as zf:
        names = zf.namelist()
        if not any(n.startswith("approval_gate/") for n in names):
            problems.append(f"{wheel.name}: no approval_gate package inside")
        for name in names:
            if not (
                name.startswith("approval_gate/")
                or (name.startswith("durable_approval_gate-") and ".dist-info/" in name)
            ):
                problems.append(f"{wheel.name}: unexpected entry {name}")
            if any(f in name for f in FORBIDDEN_PATHS):
                problems.append(f"{wheel.name}: test-only path {name}")
            elif name.endswith(".py"):
                body = zf.read(name)
                for marker in FORBIDDEN_TEXT:
                    if marker in body:
                        problems.append(f"{wheel.name}: {name} mentions {marker.decode()}")
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("FAIL: no wheel given")
        return 1
    problems = [p for a in args for p in check(Path(a))]
    for p in problems:
        print(f"FAIL: {p}")
    if not problems:
        print(f"PASS: {len(args)} wheel(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
