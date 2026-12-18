import sqlite3
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from approval_gate import runtime


def test_this_interpreter_meets_the_requirements() -> None:
    runtime.require(runtime.report())


def test_old_sqlite_is_refused() -> None:
    rep = replace(runtime.report(), sqlite_version="3.36.0")
    with pytest.raises(runtime.RuntimeRequirementError, match=r"3\.37"):
        runtime.require(rep)


def test_other_python_series_is_refused() -> None:
    rep = replace(runtime.report(), python="3.13.11")
    with pytest.raises(runtime.RuntimeRequirementError, match=r"3\.12"):
        runtime.require(rep)


def test_unthreadsafe_sqlite_is_refused() -> None:
    rep = replace(runtime.report(), sqlite_compile_options=["THREADSAFE=0"])
    with pytest.raises(runtime.RuntimeRequirementError, match="thread"):
        runtime.require(rep)


@pytest.mark.parametrize("text", ["3.37", "3.37.x", "3.\u00b2.0", "3.37.0.1.2", ""])
def test_malformed_version_is_refused(text: str) -> None:
    with pytest.raises(runtime.RuntimeRequirementError):
        runtime.parse_version(text)


def test_four_part_sqlite_versions_are_read() -> None:
    assert runtime.parse_version("3.45.3.1") == (3, 45, 3, 1)
    runtime.require(replace(runtime.report(), sqlite_version="3.45.3.1"))


def test_other_implementations_are_refused() -> None:
    with pytest.raises(runtime.RuntimeRequirementError, match="CPython"):
        runtime.require(replace(runtime.report(), implementation="PyPy"))


@pytest.mark.parametrize("version", ["3.12.0rc1", "3", "x.y"])
def test_odd_python_versions_are_refused_not_crashed(version: str) -> None:
    rep = replace(runtime.report(), python=version)
    if version == "3.12.0rc1":
        runtime.require(rep)  # a 3.12 pre-release is still the 3.12 series
    else:
        with pytest.raises(runtime.RuntimeRequirementError):
            runtime.require(rep)


def test_wal_probe_on_a_missing_directory_is_false(tmp_path: Path) -> None:
    assert runtime.wal_supported(tmp_path / "absent") is False


def test_cli_exits_nonzero_when_the_wal_directory_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert runtime.main(["--wal-dir", str(tmp_path / "absent")]) == 1
    assert '"wal_on_dir": false' in capsys.readouterr().out


def test_report_names_the_loaded_sqlite() -> None:
    assert runtime.report().sqlite_version == sqlite3.sqlite_version


def test_wal_and_strict_work_on_a_local_directory(tmp_path: Path) -> None:
    assert runtime.wal_supported(tmp_path)


@pytest.mark.skipif(not sys.platform.startswith("darwin"), reason="checks the macOS case only")
def test_macos_reports_no_pidfd() -> None:
    assert runtime.report().pidfd_available is False


@pytest.mark.linux_only
def test_linux_reports_pidfd() -> None:
    assert runtime.report().pidfd_available is True


def test_cli_exits_nonzero_when_requirements_fail(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sqlite3, "sqlite_version", "3.36.0")
    assert runtime.main([]) == 1
    assert "not met" in capsys.readouterr().out


def test_cli_exits_zero_on_this_runtime(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert runtime.main(["--wal-dir", str(tmp_path)]) == 0
    assert '"wal_on_dir": true' in capsys.readouterr().out
