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
    assert check_workflows.main([str(f) for f in files]) == 0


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
            "duplicate key",
        ),
        (lambda t: t.replace("on:\n  pull_request:\n", ""), "exactly one"),
        (lambda t: t.replace("on:\n  pull_request:\n", "on:\n"), "empty or malformed"),
        # permissions
        (lambda t: t.replace("permissions:\n  contents: read\n", ""), "top-level permissions"),
        (lambda t: t.replace("contents: read", "contents: write"), "top-level permissions"),
        (job_line("    permissions: write-all\n"), "may only narrow"),
        (job_line("    permissions: read-all\n"), "may only narrow"),
        (job_line("    permissions:\n      contents: write\n"), "may only narrow"),
        (job_line("    permissions:\n      id-token: write\n"), "may only narrow"),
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


ROUND_2 = [
    # YAML 1.1 booleans and duplicate keys must not hide a job (R2-01)
    (
        GOOD.replace(
            "jobs:\n  test:",
            "jobs:\n  yes:\n    runs-on: self-hosted\n    permissions: write-all\n    steps:\n"
            "      - uses: actions/checkout@v4\n  on:\n    runs-on: ubuntu-22.04\n    steps: []\n  test:",
        ),
        "self-hosted",
    ),
    (
        GOOD.replace("jobs:\n  test:", "jobs:\n  test:\n    runs-on: self-hosted\n    steps: []\n  test:"),
        "duplicate key",
    ),
    (
        GOOD.replace(
            "jobs:\n", "base: &b {runs-on: ubuntu-22.04}\njobs:\n  merged:\n    <<: *b\n    steps: []\n"
        ),
        "anchors and aliases",  # refused before merge keys are even considered
    ),
    # decoded secrets (R2-02)
    (
        GOOD.replace("echo ${{ secrets.GITHUB_TOKEN }}", '"echo ${{ s\\x65crets.DEPLOY_KEY }}"'),
        "secrets context",
    ),
    (
        GOOD + f'  call:\n    uses: o/r/.github/workflows/x.yml@{SHA}\n    "s\\x65crets": inherit\n',
        "passes secrets",
    ),
    # job permissions may only narrow (R2-04)
    (job_line("    permissions:\n      contents: read\n      packages: read\n")(GOOD), "may only narrow"),
    (job_line("    permissions: null\n")(GOOD), "may only narrow"),
    (job_line("    services: null\n")(GOOD), "services must be"),
    # steps must be a list (R2-03)
    (
        GOOD.replace("    steps:\n      - uses", "    steps: null\n    x:\n      - uses"),
        "steps must be a list",
    ),
]


@pytest.mark.parametrize(("text", "expected"), ROUND_2)
def test_round_two_bypasses_fail(tmp_path: Path, text: str, expected: str) -> None:
    found = problems(tmp_path, text)
    assert any(expected in p for p in found), found


def test_a_decoy_action_with_workflow_keys_is_still_an_action(tmp_path: Path) -> None:
    decoy = (
        "on: push\npermissions:\n  contents: read\njobs:\n  x:\n    runs-on: ubuntu-22.04\n    steps: []\n"
        "runs:\n  using: composite\n  steps:\n    - uses: actions/checkout@v4\n"
    )
    write(tmp_path, decoy, ".github/actions/decoy/action.yml")
    via_step = GOOD.replace(f"actions/checkout@{SHA}", "./.github/actions/decoy")
    found = problems(tmp_path, via_step)
    assert any("may not have 'on' or 'jobs'" in p for p in found) and any("checkout@v4" in p for p in found)
    direct = check_workflows.check(tmp_path / ".github/actions/decoy/action.yml", tmp_path)
    assert any("checkout@v4" in p for p in direct)


def test_docker_actions_need_a_digest_pinned_image(tmp_path: Path) -> None:
    write(tmp_path, "runs:\n  using: docker\n  image: Dockerfile\n", "a/action.yml")
    assert any("digest-pinned" in p for p in check_workflows.check(tmp_path / "a/action.yml", tmp_path))
    write(tmp_path, f"runs:\n  using: docker\n  image: docker://alpine@{DIGEST}\n", "b/action.yml")
    assert check_workflows.check(tmp_path / "b/action.yml", tmp_path) == []
    write(tmp_path, "runs:\n  using: bash\n", "c/action.yml")
    assert any("not allowed" in p for p in check_workflows.check(tmp_path / "c/action.yml", tmp_path))


def test_a_workflow_reference_cycle_fails(tmp_path: Path) -> None:
    write(tmp_path, GOOD + "  call:\n    uses: ./.github/workflows/b.yml\n", ".github/workflows/a.yml")
    write(tmp_path, GOOD + "  call:\n    uses: ./.github/workflows/a.yml\n", ".github/workflows/b.yml")
    found = check_workflows.check(tmp_path / ".github/workflows/a.yml", tmp_path)
    assert any("reference cycle" in p for p in found)


def test_default_files_skip_virtualenvs(tmp_path: Path) -> None:
    write(tmp_path, "runs:\n  using: composite\n  steps: []\n", ".venv/lib/x/action.yml")
    assert check_workflows.default_files(tmp_path) == []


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


LEAK = "${{ s\\x65crets.DEPLOY_KEY }}"


@pytest.mark.parametrize(
    "text",
    [
        GOOD.replace(
            "      - run: echo",
            f'      - run: echo "$LEAK"\n        env: !!set {{ LEAK: "{LEAK}" }}\n      - run: echo',
        ),
        GOOD.replace("      - run: echo", f'      - run: !!null "echo {LEAK}"\n      - run: echo'),
        GOOD.replace("permissions:\n", "permissions: !!omap\n", 1),
        GOOD.replace("      - run: echo", '      - run: !!bool "bad"\n      - run: echo'),
        GOOD.replace("jobs:\n", "x: &a [*a]\njobs:\n"),
        GOOD.replace("jobs:\n", "base: &b {runs-on: ubuntu-22.04}\njobs:\n"),
        GOOD.replace("runs-on: ubuntu-22.04", "runs-on: !!str ubuntu-22.04"),
    ],
)
def test_explicit_tags_anchors_and_aliases_are_refused(tmp_path: Path, text: str) -> None:
    found = problems(tmp_path, text)
    assert any("not accepted as strict YAML" in p for p in found), found


@pytest.mark.parametrize("spelling", ["true", "True", "TRUE", "false", "False", "FALSE"])
def test_yaml_12_booleans_in_every_spelling(spelling: str) -> None:
    assert isinstance(check_workflows.load(f"x: {spelling}\n")["x"], bool)
    assert check_workflows.load("x: yes\n")["x"] == "yes"


def test_a_symlinked_action_file_cannot_leave_the_repository(tmp_path: Path) -> None:
    outside = tmp_path / "outside.yml"
    outside.write_text("runs:\n  using: composite\n  steps:\n    - uses: actions/checkout@v4\n")
    repo = tmp_path / "repo"
    (repo / ".github/actions/sym").mkdir(parents=True)
    (repo / ".github/actions/sym/action.yml").symlink_to(outside)
    text = GOOD.replace(f"actions/checkout@{SHA}", "./.github/actions/sym")
    found = check_workflows.check(write(repo, text), repo)
    assert any("leaves the repository" in p for p in found), found


def test_an_action_named_file_under_workflows_is_a_workflow(tmp_path: Path) -> None:
    path = write(tmp_path, "runs:\n  using: composite\n  steps: []\n", ".github/workflows/action.yml")
    assert check_workflows.file_kind(path) == "workflow"
    assert any("may not have 'runs'" in p for p in check_workflows.check(path, tmp_path))
    assert check_workflows.default_files(tmp_path) == [path]


def test_a_job_cannot_use_a_docker_image(tmp_path: Path) -> None:
    text = GOOD + f"  img:\n    uses: docker://alpine@{DIGEST}\n"
    assert any("can't use a docker image" in p for p in problems(tmp_path, text))
