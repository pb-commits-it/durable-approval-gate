"""Fail when a GitHub Actions workflow breaks this repository's CI rules (architecture section 9, ADR 009).

Every rule fails closed: anything the checker can't positively accept is a violation.

- Every ``uses:`` is a string. Remote actions and reusable workflows are pinned to a full 40-hex commit
  SHA; ``docker://`` images are pinned by ``sha256`` digest; local ``./`` references must exist in the
  repository and are checked recursively (composite actions' steps and local reusable workflows), so
  nesting can't hide a reference.
- Job ``container:`` and ``services:`` images are pinned by ``sha256`` digest.
- Triggers come from an allowlist (``pull_request``, ``push``, ``workflow_dispatch``). A missing or
  ambiguous ``on`` (both the quoted ``"on"`` key and YAML 1.1's bare ``on``, which parses as ``True``)
  is a violation.
- The top-level ``permissions`` is exactly ``contents: read``. A job may only narrow it: a mapping whose
  values are ``read`` or ``none``. ``read-all``, ``write-all``, ``write`` and any other form are
  violations.
- A job that runs steps has ``runs-on`` set to one string from the GitHub-hosted allowlist. A job that
  calls a reusable workflow has a valid ``uses`` string and no ``runs-on`` or ``steps``.
- No secret other than ``GITHUB_TOKEN`` is reachable: any other mention of the ``secrets`` context (dot
  or bracket access, ``toJSON(secrets)``, ``secrets: inherit`` or a ``secrets:`` mapping) is a
  violation.

Usage: ``python -m tools.check_workflows [files...]``. With no files, it checks every workflow under
``.github/workflows`` and every ``action.yml``/``action.yaml`` in the repository. Exits 1 and names each
violation; exits 0 when clean.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

PINNED = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}")
DIGEST = re.compile(r"[^@\s]+@sha256:[0-9a-f]{64}")
HOSTED = frozenset({"ubuntu-22.04", "ubuntu-24.04"})
TRIGGERS = frozenset({"pull_request", "push", "workflow_dispatch"})
SECRETS_WORD = re.compile(r"\bsecrets\b", re.IGNORECASE)
TOKEN_ONLY = re.compile(r"\bsecrets\.GITHUB_TOKEN\b", re.IGNORECASE)


def _walk_uses(node: Any, where: str) -> Iterator[tuple[str, Any]]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "uses":
                yield where, value
            else:
                yield from _walk_uses(value, where)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_uses(item, where)


def _check_uses(ref: Any, path: Path, root: Path, seen: set[Path]) -> list[str]:
    if not isinstance(ref, str):
        return [f"{path}: 'uses' is not a string: {ref!r}"]
    if ref.startswith("./"):
        target = (root / ref[2:]).resolve()
        if root.resolve() not in target.parents and target != root.resolve():
            return [f"{path}: local reference leaves the repository: {ref}"]
        if target.is_dir():
            files = [target / n for n in ("action.yml", "action.yaml") if (target / n).is_file()]
            if not files:
                return [f"{path}: local action has no action.yml: {ref}"]
            target = files[0]
        if not target.is_file():
            return [f"{path}: local reference not found: {ref}"]
        return check(target, root, seen)
    if ref.startswith("docker://"):
        return (
            []
            if DIGEST.fullmatch(ref[len("docker://") :])
            else [f"{path}: docker image not pinned by digest: {ref}"]
        )
    if not PINNED.fullmatch(ref):
        return [f"{path}: action not pinned to a 40-hex commit SHA: {ref}"]
    return []


def _triggers(doc: dict[Any, Any], path: Path) -> tuple[list[str], list[str]]:
    keys = [k for k in ("on", True) if k in doc]
    if len(keys) != 1:
        return [], [f"{path}: needs exactly one 'on' key, found {len(keys)}"]
    raw = doc[keys[0]]
    if isinstance(raw, str):
        raw = [raw]
    if not (isinstance(raw, list | dict) and raw and all(isinstance(x, str) for x in raw)):
        return [], [f"{path}: 'on' is empty or malformed"]
    names = list(raw)
    bad = [n for n in names if n not in TRIGGERS]
    return names, [f"{path}: trigger {n!r} is not allowed" for n in bad]


def _image(value: Any) -> Any:
    return value.get("image") if isinstance(value, dict) else value


def _check_job(name: str, job: Any, path: Path, root: Path, seen: set[Path]) -> list[str]:
    if not isinstance(job, dict):
        return [f"{path}: job {name} is not a mapping"]
    problems: list[str] = []
    perms = job.get("permissions")
    if perms is not None and not (
        isinstance(perms, dict) and all(isinstance(v, str) and v in ("read", "none") for v in perms.values())
    ):
        problems.append(f"{path}: job {name} permissions must be a mapping of read or none, got {perms!r}")
    if "uses" in job:
        if "runs-on" in job or "steps" in job:
            problems.append(f"{path}: job {name} calls a reusable workflow and also has runs-on or steps")
        problems += _check_uses(job["uses"], path, root, seen)
        return problems
    runs_on = job.get("runs-on")
    if not isinstance(runs_on, str) or runs_on not in HOSTED:
        problems.append(f"{path}: job {name} runs-on {runs_on!r} is not one GitHub-hosted label")
    if "container" in job:
        image = _image(job["container"])
        if not (isinstance(image, str) and DIGEST.fullmatch(image)):
            problems.append(f"{path}: job {name} container image not pinned by digest: {image!r}")
    services = job.get("services")
    if services is not None:
        if not isinstance(services, dict):
            problems.append(f"{path}: job {name} services is not a mapping")
        else:
            for svc, spec in services.items():
                image = _image(spec)
                if not (isinstance(image, str) and DIGEST.fullmatch(image)):
                    problems.append(f"{path}: job {name} service {svc} image not pinned by digest: {image!r}")
    for _, ref in _walk_uses(job.get("steps", []), name):
        problems += _check_uses(ref, path, root, seen)
    return problems


def _check_secrets(text: str, path: Path) -> list[str]:
    allowed = len(TOKEN_ONLY.findall(text))
    mentioned = len(SECRETS_WORD.findall(text))
    if mentioned > allowed:
        return [f"{path}: references the secrets context beyond secrets.GITHUB_TOKEN"]
    return []


def check(path: Path, root: Path | None = None, seen: set[Path] | None = None) -> list[str]:
    """Check one workflow or action file, following local references recursively."""
    root = root or Path.cwd()
    seen = set() if seen is None else seen
    key = path.resolve()
    if key in seen:
        return []
    seen.add(key)
    text = path.read_text(encoding="utf-8")
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return [f"{path}: not valid YAML: {exc}"]
    if not isinstance(doc, dict):
        return [f"{path}: not a mapping"]
    problems = _check_secrets(text, path)
    if "runs" in doc and "jobs" not in doc:  # an action (composite, docker or javascript)
        runs = doc["runs"]
        if not isinstance(runs, dict):
            return [*problems, f"{path}: 'runs' is not a mapping"]
        if runs.get("using") == "docker":
            image = runs.get("image")
            if not (isinstance(image, str) and (image == "Dockerfile" or image.startswith("docker://"))):
                problems.append(
                    f"{path}: docker action image must be a local Dockerfile or a digest-pinned image"
                )
            elif image.startswith("docker://") and not DIGEST.fullmatch(image[len("docker://") :]):
                problems.append(f"{path}: docker action image not pinned by digest: {image}")
        for _, ref in _walk_uses(runs.get("steps", []), str(path)):
            problems += _check_uses(ref, path, root, seen)
        return problems
    _, trigger_problems = _triggers(doc, path)
    problems += trigger_problems
    if doc.get("permissions") != {"contents": "read"}:
        problems.append(f"{path}: top-level permissions must be exactly 'contents: read'")
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        return [*problems, f"{path}: no jobs"]
    for name, job in jobs.items():
        problems += _check_job(str(name), job, path, root, seen)
    return problems


def default_files(root: Path) -> list[Path]:
    files = sorted((root / ".github/workflows").glob("*.y*ml"))
    files += sorted(
        p for p in root.rglob("action.y*ml") if ".git" not in p.parts and "node_modules" not in p.parts
    )
    return files


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path.cwd()
    files = [Path(a) for a in args] or default_files(root)
    if not files:
        print("FAIL: no workflow files found")
        return 1
    seen: set[Path] = set()
    problems = [p for f in files for p in check(f, root, seen)]
    for p in problems:
        print(f"FAIL: {p}")
    if not problems:
        print(f"PASS: {len(files)} file(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
