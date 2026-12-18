import zipfile
from pathlib import Path

from tools import check_release


def wheel(tmp_path: Path, files: dict[str, str]) -> Path:
    path = tmp_path / "pkg-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as zf:
        for name, body in files.items():
            zf.writestr(name, body)
    return path


def test_a_clean_wheel_passes(tmp_path: Path) -> None:
    w = wheel(tmp_path, {"approval_gate/__init__.py": "", "approval_gate/worker.py": "print('ok')"})
    assert check_release.main([str(w)]) == 0


def test_test_code_or_pause_points_fail(tmp_path: Path) -> None:
    assert (
        check_release.main([str(wheel(tmp_path, {"approval_gate/x.py": "", "tests/killtest/paused_worker.py": ""}))])
        == 1
    )
    assert check_release.main([str(wheel(tmp_path, {"approval_gate/worker.py": "os.environ['KILLTEST_PAUSE']"}))]) == 1
    assert check_release.main([str(wheel(tmp_path, {"other/x.py": ""}))]) == 1
    assert check_release.main([]) == 1


def test_unexpected_entries_and_missing_files_fail(tmp_path: Path) -> None:
    extra = wheel(tmp_path, {"approval_gate/__init__.py": "", "fakes.py": ""})
    assert check_release.main([str(extra)]) == 1
    assert check_release.main([str(tmp_path / "absent.whl")]) == 1


def test_the_real_wheel_passes(tmp_path: Path) -> None:
    import shutil
    import subprocess

    if shutil.which("uv") is None:
        import pytest

        pytest.skip("uv is not installed here")
    root = Path(__file__).resolve().parents[2]
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(tmp_path), "-q"], cwd=root, check=True)
    built = sorted(tmp_path.glob("*.whl"))
    assert built and check_release.main([str(w) for w in built]) == 0
