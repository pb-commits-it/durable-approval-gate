from pathlib import Path

import pytest

from tools import check_workflows

ROOT = Path(__file__).resolve().parents[2]
SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"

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


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "wf.yml"
    path.write_text(text)
    return path


def test_repository_workflows_pass() -> None:
    files = sorted((ROOT / ".github/workflows").glob("*.yml"))
    assert files
    assert [p for f in files for p in check_workflows.check(f)] == []


def test_a_clean_workflow_passes(tmp_path: Path) -> None:
    assert check_workflows.check(write(tmp_path, GOOD)) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda t: t.replace(f"@{SHA}", "@v7"), "not pinned"),
        (lambda t: t.replace(f"@{SHA}", f"@{SHA[:12]}"), "not pinned"),
        (lambda t: t.replace("  pull_request:", "  pull_request_target:"), "pull_request_target"),
        (lambda t: t.replace("permissions:\n  contents: read\n", ""), "top-level permissions"),
        (lambda t: t.replace("contents: read", "contents: write"), "top-level permissions"),
        (lambda t: t.replace("runs-on: ubuntu-22.04", "runs-on: [self-hosted, linux]"), "self-hosted"),
        (lambda t: t.replace("runs-on: ubuntu-22.04", "runs-on: my-box"), "not a GitHub-hosted label"),
        (lambda t: t.replace("secrets.GITHUB_TOKEN", "secrets.DEPLOY_KEY"), "DEPLOY_KEY"),
        (
            lambda t: t.replace(
                "    runs-on: ubuntu-22.04\n", "    runs-on: ubuntu-22.04\n    permissions: write-all\n"
            ),
            "grant writes",
        ),
        (
            lambda t: t.replace(
                "    runs-on: ubuntu-22.04\n",
                "    runs-on: ubuntu-22.04\n    permissions:\n      contents: write\n",
            ),
            "write permission",
        ),
    ],
)
def test_each_rule_fails_its_bad_case(tmp_path: Path, change, expected: str) -> None:  # type: ignore[no-untyped-def]
    problems = check_workflows.check(write(tmp_path, change(GOOD)))
    assert any(expected in p for p in problems), problems


def test_nested_reusable_workflow_refs_are_checked(tmp_path: Path) -> None:
    text = GOOD + "  call:\n    uses: someone/repo/.github/workflows/x.yml@main\n"
    assert any("not pinned" in p for p in check_workflows.check(write(tmp_path, text)))


def test_cli_exit_codes(tmp_path: Path) -> None:
    assert check_workflows.main([str(write(tmp_path, GOOD))]) == 0
    assert check_workflows.main([str(write(tmp_path, GOOD.replace(f"@{SHA}", "@v7")))]) == 1
