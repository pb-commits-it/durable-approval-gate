"""Fail when a GitHub Actions workflow breaks this repository's CI rules (architecture section 9, ADR 009).

Rules:
- every third-party ``uses:`` is pinned to a full 40-hex commit SHA, including reusable workflows;
- the workflow sets top-level ``permissions`` to ``contents: read`` and no job asks for a write scope;
- no ``pull_request_target`` trigger;
- jobs run only on GitHub-hosted runner labels, never ``self-hosted``;
- no secret other than ``GITHUB_TOKEN`` is referenced.

Usage: ``python -m tools.check_workflows [files...]``. Exits 1 and names each violation; exits 0 when clean.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

PINNED = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
HOSTED = {"ubuntu-22.04", "ubuntu-24.04"}
SECRET = re.compile(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)")


def _uses(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "uses" and isinstance(value, str):
                yield value
            else:
                yield from _uses(value)
    elif isinstance(node, list):
        for item in node:
            yield from _uses(item)


def _triggers(doc: dict[Any, Any]) -> list[str]:
    # PyYAML reads the bare key `on` as boolean True.
    raw = doc.get("on", doc.get(True))
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, dict):
        return [str(k) for k in raw]
    return []


def _labels(runs_on: Any) -> list[str]:
    if isinstance(runs_on, str):
        return [runs_on]
    if isinstance(runs_on, list):
        return [str(x) for x in runs_on]
    if isinstance(runs_on, dict):
        out = [str(runs_on.get("group", "group"))]
        labels = runs_on.get("labels", [])
        out += [labels] if isinstance(labels, str) else [str(x) for x in labels]
        return out
    return [repr(runs_on)]


def check(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    problems: list[str] = []
    if not isinstance(doc, dict):
        return [f"{path}: not a workflow mapping"]
    for ref in _uses(doc):
        if ref.startswith("./"):
            continue
        if not PINNED.match(ref):
            problems.append(f"{path}: action not pinned to a 40-hex commit SHA: {ref}")
    if "pull_request_target" in _triggers(doc):
        problems.append(f"{path}: pull_request_target trigger is not allowed")
    if doc.get("permissions") != {"contents": "read"}:
        problems.append(f"{path}: top-level permissions must be exactly 'contents: read'")
    jobs = doc.get("jobs") or {}
    if not isinstance(jobs, dict) or not jobs:
        problems.append(f"{path}: no jobs")
        jobs = {}
    for name, job in jobs.items():
        if not isinstance(job, dict):
            problems.append(f"{path}: job {name} is not a mapping")
            continue
        perms = job.get("permissions")
        if isinstance(perms, str) and perms != "read-all":
            problems.append(f"{path}: job {name} permissions {perms!r} grant writes")
        elif isinstance(perms, dict) and any(v == "write" for v in perms.values()):
            problems.append(f"{path}: job {name} asks for a write permission")
        if "uses" in job:
            continue  # reusable workflow call: its ref is checked above
        for label in _labels(job.get("runs-on")):
            if label not in HOSTED:
                problems.append(f"{path}: job {name} runs on {label!r}, not a GitHub-hosted label")
    for secret in SECRET.findall(text):
        if secret != "GITHUB_TOKEN":
            problems.append(f"{path}: references secret {secret}")
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    files = [Path(a) for a in args] or sorted(Path(".github/workflows").glob("*.y*ml"))
    if not files:
        print("FAIL: no workflow files found")
        return 1
    problems = [p for f in files for p in check(f)]
    for p in problems:
        print(f"FAIL: {p}")
    if not problems:
        print(f"PASS: {len(files)} workflow file(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
