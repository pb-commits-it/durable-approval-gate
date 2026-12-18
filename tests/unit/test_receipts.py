"""The kill-test receipt writer, on any system (the matrix that fills receipts runs on Linux)."""

import json
from pathlib import Path

import pytest

from tests.killtest import receipts
from tests.killtest.receipts import Receipt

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
    }.items():
        monkeypatch.setenv(k, v)
    run = receipts.ci_run()
    assert run["url"] == "https://ci.example/o/r/actions/runs/7" and run["attempt"] == "2"


def test_commit_prefers_the_ci_sha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    assert receipts.commit() == "a" * 40


def test_a_receipt_is_written_only_where_asked_and_carries_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
