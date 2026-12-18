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
