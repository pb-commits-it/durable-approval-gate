"""Local content checks whose owner-controlled policies never enter published files."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .binaries import MANIFEST, font_projection, is_binary, manifest_entries
from .name_check import check_bytes, check_text

BASELINE = ".field/setup-baseline.json"
ZERO = "0" * 40
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
DEFAULT_SETUP_TERMS = Path.home() / ".config/field-deployment/setup-terms.txt"
DEFAULT_ATTRIBUTION_TERMS = Path.home() / ".config/field-deployment/attribution-terms.txt"


def git(*args: str, optional: bool = False) -> bytes | None:
    result = subprocess.run(["git", *args], capture_output=True)
    if result.returncode:
        if optional:
            return None
        raise ValueError("repository check failed")
    return result.stdout


def required(*args: str) -> bytes:
    value = git(*args)
    assert value is not None
    return value


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate configuration key")
        result[key] = value
    return result


def parse_baseline(body: bytes) -> str:
    value = json.loads(body, object_pairs_hook=unique_object)
    if (
        not isinstance(value, dict)
        or set(value) != {"schema", "commit"}
        or value["schema"] != "field.setup-baseline.v1"
        or not isinstance(value["commit"], str)
        or not re.fullmatch(r"[0-9a-f]{40}", value["commit"])
    ):
        raise ValueError("invalid setup baseline")
    return str(value["commit"])


def baseline(tip: str | None) -> str:
    root = Path(required("rev-parse", "--show-toplevel").decode().strip()).resolve()
    path = root / BASELINE
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("setup baseline must be an ordinary file")
    value = parse_baseline(path.read_bytes())
    indexed = git("show", f":{BASELINE}", optional=True)
    if indexed is not None and parse_baseline(indexed) != value:
        raise ValueError("staged setup baseline differs")
    if tip is not None:
        # Once recorded, changing or deleting the baseline cannot exempt later content.
        revisions = required("rev-list", "--reverse", tip, "--", BASELINE).decode().splitlines()
        for revision in revisions:
            recorded = required("show", f"{revision}:{BASELINE}")
            if parse_baseline(recorded) != value:
                raise ValueError("recorded setup baseline changed")
        if revisions and indexed is None:
            raise ValueError("recorded setup baseline removed from index")
    if value != ZERO:
        if tip is None:
            raise ValueError("baseline cannot precede an unborn history")
        required("cat-file", "-e", value + "^{commit}")
        required("merge-base", "--is-ancestor", value, tip)
    return value


def changed_content(base: str, tip: str | None, terms: Path) -> bool:
    revisions = [base, tip] if tip is not None else ["--cached", base]
    names = required("diff", "--no-renames", "--name-only", "--diff-filter=AMT", "-z", *revisions)
    paths = [name.decode("utf-8") for name in names.split(b"\0") if name]

    def read(path: str) -> bytes:
        return required("show", f"{tip or ''}:{path}")

    entries: dict[str, dict[str, Any]] | None = None
    for path in paths:
        if not check_text(path, terms):
            return False
        body = read(path)
        if is_binary(path, body):
            if entries is None:
                entries = manifest_entries(
                    git("show", f"{tip or ''}:{MANIFEST}", optional=True), read, terms
                )
            if path not in entries:
                return False
            font_projection(path, body, entries[path], terms)
        else:
            patch = required(
                "diff",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                "--unified=0",
                *revisions,
                "--",
                path,
            )
            added = []
            in_hunk = False
            for line in patch.splitlines():
                if line.startswith(b"@@"):
                    in_hunk = True
                elif in_hunk and line.startswith(b"+"):
                    added.append(line[1:])
            additions = b"\n".join(added)
            if not check_bytes(additions, terms):
                return False
    return True


def setup_history(tip: str, terms: Path) -> bool:
    if not check_text("", terms):
        return False
    oid = required("rev-parse", "--verify", tip + "^{commit}").decode().strip()
    start = baseline(oid)
    args = [oid] + (["^" + start] if start != ZERO else [])
    for commit in required("rev-list", "--reverse", *args).decode().splitlines():
        message = required("show", "-s", "--format=%B", commit)
        if not check_bytes(message, terms):
            return False
        parents = required("show", "-s", "--format=%P", commit).decode().split()
        if not changed_content(parents[0] if parents else EMPTY_TREE, commit, terms):
            return False
    return True


def setup_tree(tip: str, terms: Path) -> bool:
    if not check_text("", terms):
        return False
    oid = required("rev-parse", "--verify", tip + "^{commit}").decode().strip()
    baseline(oid)
    return changed_content(EMPTY_TREE, oid, terms)


def setup_staged(terms: Path, tree: bool = False) -> bool:
    if not check_text("", terms):
        return False
    head = git("rev-parse", "--verify", "HEAD", optional=True)
    tip = head.decode().strip() if head else None
    baseline(tip)
    return changed_content(EMPTY_TREE if tree else tip or EMPTY_TREE, None, terms)
