"""The kill-test receipt writer, on any system (the matrix that fills receipts runs on Linux)."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.killtest import receipts
from tests.killtest.receipts import Receipt
from tools import proof

MOUNTINFO = """\
22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw
30 22 0:26 / /tmp rw,nosuid shared:5 - tmpfs tmpfs rw
31 22 8:2 / /home/runner/work rw,relatime shared:6 - xfs /dev/sda2 rw
"""


def test_filesystem_type_picks_the_longest_matching_mount(tmp_path: Path) -> None:
    info = tmp_path / "mountinfo"
    info.write_text(MOUNTINFO)
    assert receipts.filesystem_type(Path("/home/runner/work/x"), info, resolve=False) == "xfs"
    assert receipts.filesystem_type(Path("/tmp/a/b"), info, resolve=False) == "tmpfs"
    assert receipts.filesystem_type(Path("/var/lib/x"), info, resolve=False) == "ext4"
    assert receipts.filesystem_type(Path("/x"), tmp_path / "absent") is None


def test_ci_run_names_the_run_or_says_why_not(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    assert receipts.ci_run() == {"url": None, "reason": "not a CI run"}
    for k, v in {
        "GITHUB_RUN_ID": "7",
        "GITHUB_SERVER_URL": "https://ci.example",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/heads/main",
    }.items():
        monkeypatch.setenv(k, v)
    run = receipts.ci_run()
    assert run["url"] == "https://ci.example/o/r/actions/runs/7" and run["attempt"] == "2"
    assert (run["event"], run["ref"]) == ("push", "refs/heads/main")


def test_commit_prefers_the_ci_sha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    assert receipts.commit() == "a" * 40


def test_a_receipt_is_written_only_where_asked_and_carries_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KILLTEST_HEAD_COMMIT", raising=False)
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    r = Receipt(case="K1", title="Kill during Waiting", expected="settled", state_dir=tmp_path)
    r.observe("worker_killed", pid=123, signal=9)
    r.acknowledged.append("A-1035")
    monkeypatch.delenv("KILLTEST_RECEIPTS", raising=False)
    assert r.write("pass", None) is None
    monkeypatch.setenv("KILLTEST_RECEIPTS", str(tmp_path / "out"))
    path = r.write("fail", "AssertionError: x")
    assert path is not None
    body = json.loads(path.read_text())
    assert body["schema"] == receipts.SCHEMA and body["case"] == "K1" and body["outcome"] == "fail"
    assert body["error"] == "AssertionError: x" and body["acknowledged"] == ["A-1035"]
    assert body["observations"][0]["what"] == "worker_killed" and body["observations"][0]["signal"] == 9
    assert set(body["environment"]) == {"runtime", "kernel", "machine", "filesystem", "commit", "ci"}


def written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("KILLTEST_RECEIPTS", str(tmp_path / "out"))
    path = Receipt(case="K1", title="Kill during Waiting", expected="settled", state_dir=tmp_path).write("pass", None)
    assert path is not None
    body: dict[str, Any] = json.loads(path.read_text())
    return body


def test_a_pull_request_receipt_records_its_head_beside_the_merge_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_SHA", "e" * 40)  # refs/pull/<n>/merge on a pull_request run
    monkeypatch.setenv("KILLTEST_HEAD_COMMIT", "9" * 40)
    env = written(tmp_path, monkeypatch)["environment"]
    assert (env["commit"], env["head_commit"]) == ("e" * 40, "9" * 40)


def test_a_ci_receipt_without_a_head_from_the_workflow_leaves_head_commit_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_SHA", "e" * 40)
    monkeypatch.delenv("KILLTEST_HEAD_COMMIT", raising=False)
    env = written(tmp_path, monkeypatch)["environment"]
    assert env["commit"] == "e" * 40 and "head_commit" not in env


def test_outside_ci_the_head_is_the_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    monkeypatch.delenv("KILLTEST_HEAD_COMMIT", raising=False)
    monkeypatch.setattr(receipts, "commit", lambda: "c" * 40)
    env = written(tmp_path, monkeypatch)["environment"]
    assert env["head_commit"] == env["commit"] == "c" * 40


def test_a_written_receipt_passes_the_proof_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the writer produces on a push run on main is what the proof tool counts."""
    for k, v in {
        "GITHUB_SHA": "1" * 40,
        "KILLTEST_HEAD_COMMIT": "1" * 40,
        "GITHUB_RUN_ID": "7",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/heads/main",
    }.items():
        monkeypatch.setenv(k, v)
    body = written(tmp_path, monkeypatch)
    assert proof.problems_with(body) == []
    body["environment"]["filesystem"] = "ext4"  # the CI job checks ext4; this test may run anywhere
    assert proof.not_counted(body) is None
