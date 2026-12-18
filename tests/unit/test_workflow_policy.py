from collections.abc import Callable
from pathlib import Path

import pytest

from tools import check_workflows

ROOT = Path(__file__).resolve().parents[2]
SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
DIGEST = "sha256:" + "a" * 64

GOOD = f"""
name: ok
on:
  pull_request:
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-22.04
    steps:
      - uses: actions/checkout@{SHA}
      - run: echo ${{{{ secrets.GITHUB_TOKEN }}}}
"""


def write(tmp_path: Path, text: str, name: str = "wf.yml") -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def problems(tmp_path: Path, text: str) -> list[str]:
    return check_workflows.check(write(tmp_path, text), tmp_path)


def test_repository_workflows_and_actions_pass() -> None:
    files = check_workflows.default_files(ROOT)
    assert files
    seen: set[Path] = set()
    assert [p for f in files for p in check_workflows.check(f, ROOT, seen)] == []


def test_a_clean_workflow_passes(tmp_path: Path) -> None:
    assert problems(tmp_path, GOOD) == []


Change = Callable[[str], str]


def job_line(extra: str) -> Change:
    return lambda t: t.replace("    runs-on: ubuntu-22.04\n", "    runs-on: ubuntu-22.04\n" + extra)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        # pinning
        (lambda t: t.replace(f"@{SHA}", "@v7"), "not pinned"),
        (lambda t: t.replace(f"@{SHA}", f"@{SHA[:12]}"), "not pinned"),
        (lambda t: t.replace(f"actions/checkout@{SHA}", f'"actions/checkout@{SHA}\\n"'), "not pinned"),
        (lambda t: t.replace(f"actions/checkout@{SHA}", "null"), "not a string"),
        (lambda t: t.replace(f"actions/checkout@{SHA}", "docker://alpine:3"), "not pinned by digest"),
        (job_line("    container: node:latest\n"), "container image not pinned"),
        (job_line("    container:\n      image: node:24\n"), "container image not pinned"),
        (job_line("    services:\n      db:\n        image: postgres:17\n"), "service db image not pinned"),
        # triggers
        (lambda t: t.replace("  pull_request:", "  pull_request_target:"), "pull_request_target"),
        (lambda t: t.replace("  pull_request:", "  workflow_run:"), "workflow_run"),
        (
            lambda t: t.replace("on:\n  pull_request:\n", '"on": push\non:\n  pull_request_target:\n'),
            "exactly one",
        ),
        (lambda t: t.replace("on:\n  pull_request:\n", ""), "exactly one"),
        (lambda t: t.replace("on:\n  pull_request:\n", "on:\n"), "empty or malformed"),
        # permissions
        (lambda t: t.replace("permissions:\n  contents: read\n", ""), "top-level permissions"),
        (lambda t: t.replace("contents: read", "contents: write"), "top-level permissions"),
        (job_line("    permissions: write-all\n"), "mapping of read or none"),
        (job_line("    permissions: read-all\n"), "mapping of read or none"),
        (job_line("    permissions:\n      contents: write\n"), "mapping of read or none"),
        (job_line("    permissions:\n      id-token: write\n"), "mapping of read or none"),
        # runners
        (
            lambda t: t.replace("runs-on: ubuntu-22.04", "runs-on: [self-hosted, linux]"),
            "not one GitHub-hosted",
        ),
        (lambda t: t.replace("runs-on: ubuntu-22.04", "runs-on: my-box"), "not one GitHub-hosted"),
        (lambda t: t.replace("runs-on: ubuntu-22.04", "runs-on: []"), "not one GitHub-hosted"),
        (
            lambda t: t.replace("runs-on: ubuntu-22.04", "runs-on:\n      group: ubuntu-22.04"),
            "not one GitHub-hosted",
        ),
        (lambda t: t.replace("runs-on: ubuntu-22.04", "runs-on: [ubuntu-22.04]"), "not one GitHub-hosted"),
        (
            lambda t: t.replace("runs-on: ubuntu-22.04", "uses: null\n    runs-on: self-hosted"),
            "reusable workflow",
        ),
        # secrets
        (lambda t: t.replace("secrets.GITHUB_TOKEN", "secrets.DEPLOY_KEY"), "secrets context"),
        (lambda t: t.replace("secrets.GITHUB_TOKEN", "secrets['DEPLOY_KEY']"), "secrets context"),
        (lambda t: t.replace("secrets.GITHUB_TOKEN", "toJSON(secrets)"), "secrets context"),
        (lambda t: t.replace("secrets.GITHUB_TOKEN", "SECRETS.deploy"), "secrets context"),
    ],
)
def test_each_rule_fails_its_bad_case(tmp_path: Path, change: Change, expected: str) -> None:
    found = problems(tmp_path, change(GOOD))
    assert any(expected in p for p in found), found


def test_digest_pinned_containers_pass(tmp_path: Path) -> None:
    text = job_line(f"    container: node@{DIGEST}\n    services:\n      db:\n        image: pg@{DIGEST}\n")(
        GOOD
    )
    assert problems(tmp_path, text) == []


def test_reusable_workflow_jobs(tmp_path: Path) -> None:
    ok = GOOD + f"  call:\n    uses: someone/repo/.github/workflows/x.yml@{SHA}\n"
    assert problems(tmp_path, ok) == []
    unpinned = GOOD + "  call:\n    uses: someone/repo/.github/workflows/x.yml@main\n"
    assert any("not pinned" in p for p in problems(tmp_path, unpinned))
    inherit = GOOD + f"  call:\n    uses: someone/repo/.github/workflows/x.yml@{SHA}\n    secrets: inherit\n"
    assert any("secrets context" in p for p in problems(tmp_path, inherit))
    with_runner = GOOD + f"  call:\n    uses: o/r/.github/workflows/x.yml@{SHA}\n    runs-on: ubuntu-22.04\n"
    assert any("also has runs-on" in p for p in problems(tmp_path, with_runner))


def test_nested_local_actions_are_followed(tmp_path: Path) -> None:
    write(
        tmp_path,
        "runs:\n  using: composite\n  steps:\n    - uses: actions/setup-node@v4\n",
        ".github/actions/x/action.yml",
    )
    text = GOOD.replace(f"actions/checkout@{SHA}", "./.github/actions/x")
    assert any("setup-node@v4" in p for p in problems(tmp_path, text))
    write(
        tmp_path,
        f"runs:\n  using: composite\n  steps:\n    - uses: actions/setup-node@{SHA}\n",
        ".github/actions/x/action.yml",
    )
    assert problems(tmp_path, text) == []


def test_missing_or_escaping_local_references_fail(tmp_path: Path) -> None:
    missing = GOOD.replace(f"actions/checkout@{SHA}", "./.github/actions/absent")
    assert any("not found" in p for p in problems(tmp_path, missing))
    escape = GOOD.replace(f"actions/checkout@{SHA}", "./../outside")
    assert any("leaves the repository" in p for p in problems(tmp_path, escape))


def test_local_reusable_workflow_is_followed(tmp_path: Path) -> None:
    inner = GOOD.replace(f"@{SHA}", "@v1")
    write(tmp_path, inner, ".github/workflows/inner.yml")
    outer = GOOD + "  call:\n    uses: ./.github/workflows/inner.yml\n"
    assert any("@v1" in p for p in problems(tmp_path, outer))


def test_default_files_include_actions(tmp_path: Path) -> None:
    write(tmp_path, GOOD, ".github/workflows/a.yaml")
    write(tmp_path, "runs:\n  using: composite\n  steps: []\n", "action.yml")
    names = sorted(p.name for p in check_workflows.default_files(tmp_path))
    assert names == ["a.yaml", "action.yml"]


def test_cli_exit_codes(tmp_path: Path) -> None:
    assert check_workflows.main([str(write(tmp_path, GOOD))]) == 0
    assert check_workflows.main([str(write(tmp_path, GOOD.replace(f"@{SHA}", "@v7"), "bad.yml"))]) == 1
