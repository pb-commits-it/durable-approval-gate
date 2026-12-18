"""Fail when a GitHub Actions workflow or action breaks this repository's CI rules (architecture §9, ADR 009).

Every rule fails closed: anything the checker can't positively accept is a violation.

- Files are parsed strictly: no explicit tags (``!!set``, ``!!omap``, ``!!null`` and the rest), no anchors or
  aliases, YAML 1.2 booleans only (``true``/``false`` in their three spellings; ``on``, ``yes``, ``no`` and
  ``off`` stay strings), string mapping keys only, and no duplicate or merge (``<<``) keys. GitHub ignores
  container tags, so a tag could make this checker see a different document than GitHub runs.
- Every ``uses:`` is a string. Remote actions and reusable workflows are pinned to a full 40-hex commit
  SHA; ``docker://`` images are pinned by ``sha256`` digest. Local ``./`` references must exist in the
  repository and are checked as what the caller expects: a job-level ``uses`` names a workflow, a
  step-level ``uses`` names an action. Cycles fail.
- Actions use ``composite``, ``docker`` (a digest-pinned image, never a local Dockerfile), ``node20`` or
  ``node24``, and a composite action's ``steps`` is a list of mappings.
- Job ``container:`` and ``services:`` images are pinned by digest; ``null`` is not accepted.
- Triggers come from an allowlist (``pull_request``, ``push``, ``workflow_dispatch``); exactly one ``on``.
- The top-level ``permissions`` is exactly ``contents: read``. A job may only narrow it: a mapping whose
  only key is ``contents`` and whose value is ``read`` or ``none``.
- A job that runs steps has ``runs-on`` set to one string from the GitHub-hosted allowlist and a list of
  step mappings. A job that calls a reusable workflow has a valid ``uses`` and no ``runs-on`` or ``steps``.
- No secret other than ``GITHUB_TOKEN`` is reachable: any other mention of the ``secrets`` context, in the
  raw text or in any decoded key or value (escapes included), and any ``secrets:`` on a job, is a violation.

Usage: ``python -m tools.check_workflows [files...]``. With no files, it checks every workflow under
``.github/workflows`` and every ``action.yml``/``action.yaml`` in the repository. Exits 1 and names each
violation; exits 0 when clean.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, Node

PINNED = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}")
DIGEST = re.compile(r"[^@\s]+@sha256:[0-9a-f]{64}")
HOSTED = frozenset({"ubuntu-22.04", "ubuntu-24.04"})
TRIGGERS = frozenset({"pull_request", "push", "workflow_dispatch"})
ACTION_RUNTIMES = frozenset({"composite", "docker", "node20", "node24"})
SECRETS_WORD = re.compile(r"\bsecrets\b", re.IGNORECASE)
TOKEN_ONLY = re.compile(r"\bsecrets\.GITHUB_TOKEN\b", re.IGNORECASE)
SKIP_DIRS = frozenset({".git", "node_modules", ".venv"})

Kind = Literal["workflow", "action"]


class StrictLoader(yaml.SafeLoader):
    """SafeLoader with YAML 1.2 booleans, string keys only, and no duplicate or merge keys."""


StrictLoader.yaml_implicit_resolvers = {
    first: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:bool"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
StrictLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)


def _strict_mapping(loader: yaml.SafeLoader, node: Node, deep: bool = False) -> dict[Any, Any]:
    if not isinstance(node, MappingNode):
        raise ConstructorError(None, None, "expected a mapping", node.start_mark)
    seen: set[str] = set()
    for key_node, _ in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":
            raise ConstructorError(None, None, "merge keys are not allowed", key_node.start_mark)
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str):
            raise ConstructorError(None, None, f"mapping key {key!r} is not a string", key_node.start_mark)
        if key in seen:
            raise ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _strict_mapping)


class Refused(yaml.YAMLError):
    """The document uses YAML features this checker refuses rather than interprets."""


def load(text: str) -> Any:
    """Parse strictly. Explicit tags, anchors and aliases are refused before anything is constructed."""
    for event in yaml.parse(text, Loader=StrictLoader):
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise Refused("anchors and aliases are not allowed")
        tag = getattr(event, "tag", None)
        if tag is not None:
            raise Refused(f"explicit tag {tag!r} is not allowed")
    try:
        return yaml.load(text, Loader=StrictLoader)  # StrictLoader is a SafeLoader subclass
    except (KeyError, ValueError, TypeError, RecursionError) as exc:
        raise Refused(f"not accepted: {type(exc).__name__}") from exc


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(key)
            yield from _strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)


def _check_secrets(text: str, doc: Any, path: Path) -> list[str]:
    for source in [text, *_strings(doc)]:
        if len(SECRETS_WORD.findall(source)) > len(TOKEN_ONLY.findall(source)):
            return [f"{path}: references the secrets context beyond secrets.GITHUB_TOKEN"]
    return []


class Checker:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.done: set[tuple[Path, Kind]] = set()

    def uses(self, ref: Any, path: Path, expect: Kind, stack: tuple[Path, ...]) -> list[str]:
        if not isinstance(ref, str):
            return [f"{path}: 'uses' is not a string: {ref!r}"]
        if ref.startswith("./"):
            target = (self.root / ref[2:]).resolve()
            if self.root not in target.parents:
                return [f"{path}: local reference leaves the repository: {ref}"]
            if expect == "action":
                if not target.is_dir():
                    return [f"{path}: local action not found: {ref}"]
                files = [target / n for n in ("action.yml", "action.yaml") if (target / n).is_file()]
                if not files:
                    return [f"{path}: local action has no action.yml: {ref}"]
                target = files[0].resolve()
                if self.root not in target.parents:
                    return [f"{path}: local reference leaves the repository: {ref}"]
            elif not target.is_file():
                return [f"{path}: local workflow not found: {ref}"]
            return self.check(target, expect, stack)
        if ref.startswith("docker://"):
            if expect == "workflow":
                return [f"{path}: a job can't use a docker image: {ref}"]
            image = ref[len("docker://") :]
            return [] if DIGEST.fullmatch(image) else [f"{path}: docker image not pinned by digest: {ref}"]
        if not PINNED.fullmatch(ref):
            return [f"{path}: action not pinned to a 40-hex commit SHA: {ref}"]
        return []

    def steps(self, steps: Any, path: Path, where: str, stack: tuple[Path, ...]) -> list[str]:
        if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
            return [f"{path}: {where} steps must be a list of mappings"]
        problems: list[str] = []
        for step in steps:
            if "uses" in step:
                problems += self.uses(step["uses"], path, "action", stack)
        return problems

    def check(self, path: Path, kind: Kind, stack: tuple[Path, ...] = ()) -> list[str]:
        key = path.resolve()
        if key in stack:
            return [f"{path}: reference cycle"]
        if (key, kind) in self.done:
            return []
        self.done.add((key, kind))
        text = path.read_text(encoding="utf-8")
        try:
            doc = load(text)
        except yaml.YAMLError as exc:
            return [f"{path}: not accepted as strict YAML: {exc}"]
        if not isinstance(doc, dict):
            return [f"{path}: not a mapping"]
        problems = _check_secrets(text, doc, path)
        inner = (*stack, key)
        if kind == "action":
            return problems + self.action(doc, path, inner)
        return problems + self.workflow(doc, path, inner)

    def action(self, doc: dict[str, Any], path: Path, stack: tuple[Path, ...]) -> list[str]:
        problems: list[str] = []
        if "on" in doc or "jobs" in doc:
            problems.append(f"{path}: an action may not have 'on' or 'jobs'")
        runs = doc.get("runs")
        if not isinstance(runs, dict):
            return [*problems, f"{path}: 'runs' must be a mapping"]
        using = runs.get("using")
        if using not in ACTION_RUNTIMES:
            return [*problems, f"{path}: runs.using {using!r} is not allowed"]
        if using == "composite":
            problems += self.steps(runs.get("steps"), path, "composite action", stack)
        elif using == "docker":
            image = runs.get("image")
            if not (isinstance(image, str) and image.startswith("docker://") and DIGEST.fullmatch(image[9:])):
                problems.append(f"{path}: docker action image must be a digest-pinned docker:// image")
        return problems

    def workflow(self, doc: dict[str, Any], path: Path, stack: tuple[Path, ...]) -> list[str]:
        problems: list[str] = []
        if "runs" in doc:
            problems.append(f"{path}: a workflow may not have 'runs'")
        if "on" not in doc:
            problems.append(f"{path}: needs exactly one 'on' key")
        else:
            raw = doc["on"]
            names = [raw] if isinstance(raw, str) else raw
            if not (isinstance(names, list | dict) and names and all(isinstance(n, str) for n in names)):
                problems.append(f"{path}: 'on' is empty or malformed")
            else:
                problems += [f"{path}: trigger {n!r} is not allowed" for n in names if n not in TRIGGERS]
        if doc.get("permissions") != {"contents": "read"}:
            problems.append(f"{path}: top-level permissions must be exactly 'contents: read'")
        jobs = doc.get("jobs")
        if not isinstance(jobs, dict) or not jobs:
            return [*problems, f"{path}: no jobs"]
        for name, job in jobs.items():
            problems += self.job(name, job, path, stack)
        return problems

    def job(self, name: str, job: Any, path: Path, stack: tuple[Path, ...]) -> list[str]:
        if not isinstance(job, dict):
            return [f"{path}: job {name} is not a mapping"]
        problems: list[str] = []
        if "permissions" in job:
            perms = job["permissions"]
            narrows = (
                isinstance(perms, dict)
                and set(perms) <= {"contents"}
                and all(v in ("read", "none") for v in perms.values())
            )
            if not narrows:
                problems.append(
                    f"{path}: job {name} permissions may only narrow contents: read, got {perms!r}"
                )
        if "secrets" in job:
            problems.append(f"{path}: job {name} passes secrets")
        if "uses" in job:
            if "runs-on" in job or "steps" in job:
                problems.append(f"{path}: job {name} calls a reusable workflow and also has runs-on or steps")
            return problems + self.uses(job["uses"], path, "workflow", stack)
        runs_on = job.get("runs-on")
        if not isinstance(runs_on, str) or runs_on not in HOSTED:
            problems.append(f"{path}: job {name} runs-on {runs_on!r} is not one GitHub-hosted label")
        if "container" in job:
            spec = job["container"]
            image = spec.get("image") if isinstance(spec, dict) else spec
            if not (isinstance(image, str) and DIGEST.fullmatch(image)):
                problems.append(f"{path}: job {name} container image not pinned by digest: {image!r}")
        if "services" in job:
            services = job["services"]
            if not isinstance(services, dict) or not services:
                problems.append(f"{path}: job {name} services must be a non-empty mapping")
            else:
                for svc, spec in services.items():
                    image = spec.get("image") if isinstance(spec, dict) else None
                    if not (isinstance(image, str) and DIGEST.fullmatch(image)):
                        problems.append(
                            f"{path}: job {name} service {svc} image not pinned by digest: {image!r}"
                        )
        problems += self.steps(job.get("steps"), path, f"job {name}", stack)
        return problems


def file_kind(path: Path) -> Kind:
    """Anything under .github/workflows is a workflow; elsewhere, action.yml/action.yaml are actions."""
    if ".github/workflows" in path.resolve().as_posix():
        return "workflow"
    return "action" if path.name in ("action.yml", "action.yaml") else "workflow"


def check(path: Path, root: Path | None = None, kind: Kind | None = None) -> list[str]:
    """Check one file. Without ``kind``, files named action.yml/action.yaml are actions, others workflows."""
    return Checker(root or Path.cwd()).check(path, kind or file_kind(path))


def default_files(root: Path) -> list[Path]:
    files = sorted((root / ".github/workflows").glob("*.y*ml"))
    files += sorted(
        p
        for p in root.rglob("action.y*ml")
        if not SKIP_DIRS.intersection(p.relative_to(root).parts) and ".github/workflows" not in p.as_posix()
    )
    return files


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path.cwd()
    files = [Path(a) for a in args] or default_files(root)
    if not files:
        print("FAIL: no workflow files found")
        return 1
    checker = Checker(root)
    problems = [p for f in files for p in checker.check(f, file_kind(f))]
    for p in problems:
        print(f"FAIL: {p}")
    if not problems:
        print(f"PASS: {len(files)} file(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
