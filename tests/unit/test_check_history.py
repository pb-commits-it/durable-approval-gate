"""scripts/ci/check-history.sh: argument checks, and a real run over a throwaway repository."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/check-history.sh"
ZERO = "0" * 40
NAME = "pb-commits-it"
EMAIL = "288492227+pb-commits-it@users.noreply.github.com"


def run(cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    base = {"PATH": os.environ["PATH"], "HOME": str(cwd)}
    return subprocess.run(["sh", str(SCRIPT)], cwd=cwd, env={**base, **env}, capture_output=True, text=True)


def commit(repo: Path, message: str, email: str = EMAIL) -> str:
    (repo / "f.txt").write_text(message)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": NAME,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": NAME,
        "GIT_COMMITTER_EMAIL": email,
    }
    git = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "add", "f.txt"], check=True, env=env)
    subprocess.run([*git, "commit", "-q", "-m", message], check=True, env=env)
    return subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, env=env, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    return tmp_path


@pytest.mark.parametrize(
    "env",
    [
        {"EVENT": "schedule"},
        {"EVENT": "pull_request", "PR_BASE": ZERO, "PR_HEAD": "a" * 40},
        {"EVENT": "pull_request", "PR_BASE": "a" * 40, "PR_HEAD": "not-a-sha"},
        {"EVENT": "pull_request", "PR_BASE": "a" * 40},
        {"EVENT": "push", "PUSH_AFTER": ZERO},
        {"EVENT": "push", "PUSH_AFTER": "a" * 40, "PUSH_BEFORE": "a" * 39},
    ],
)
def test_bad_arguments_fail(repo: Path, env: dict[str, str]) -> None:
    result = run(repo, **env)
    assert result.returncode == 1 and "FAIL" in result.stdout


needs_gitleaks = pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks is not installed here")


@needs_gitleaks
def test_first_push_and_pull_request_ranges_pass(repo: Path) -> None:
    first = commit(repo, "First change")
    second = commit(repo, "Second change")
    assert run(repo, EVENT="push", PUSH_BEFORE=ZERO, PUSH_AFTER=second).returncode == 0
    assert run(repo, EVENT="push", PUSH_BEFORE=first, PUSH_AFTER=second).returncode == 0
    assert run(repo, EVENT="pull_request", PR_BASE=first, PR_HEAD=second).returncode == 0


@needs_gitleaks
def test_a_foreign_identity_anywhere_in_the_range_fails(repo: Path) -> None:
    first = commit(repo, "First change")
    commit(repo, "Second change", email="someone@example.com")
    third = commit(repo, "Third change")
    result = run(repo, EVENT="pull_request", PR_BASE=first, PR_HEAD=third)
    assert result.returncode == 1 and "FAIL" in result.stdout


@needs_gitleaks
def test_a_real_sha_with_a_trailing_newline_is_refused_by_the_argument_check(repo: Path) -> None:
    first = commit(repo, "First change")
    for env in (
        {"EVENT": "push", "PUSH_AFTER": first + "\n"},
        {"EVENT": "pull_request", "PR_BASE": first, "PR_HEAD": first + "\nx"},
    ):
        result = run(repo, **env)
        assert result.returncode == 1 and "is not a 40-hex commit SHA" in result.stdout


def test_uppercase_hex_is_refused_whatever_the_locale(repo: Path) -> None:
    result = run(repo, EVENT="push", PUSH_AFTER="A" * 40, LC_ALL="en_US.UTF-8")
    assert result.returncode == 1 and "is not a 40-hex commit SHA" in result.stdout
