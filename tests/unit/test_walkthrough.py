"""scripts/walkthrough.sh prepares the console with the seed and the proof summary before it starts the server.

The script runs unchanged from a temporary copy of the repository root. Only the parts that need Linux, the
network or a long-running process are replaced, by stand-ins on PATH and in the copy's ``.venv``: ``uv sync``,
``npm ci``/``npm run build``, the runtime check, and the server (which records what it was started with and
exits). The seed export and ``tools.proof`` run for real on the committed receipts.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "walkthrough.sh"
PROOF = "web/dist/proof/approval-gate.proof.v1.json"

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")


def _executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def run_walkthrough(tmp_path: Path, script: Path = SCRIPT, receipts: bool = True) -> tuple[Path, list[str]]:
    """Run the walkthrough script from a copy of the root; return that root and the server's arguments."""
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(script, root / "scripts" / "walkthrough.sh")
    (root / "web").mkdir()
    (root / "web" / "package.json").write_text("{}\n", encoding="utf-8")
    (root / "tools").symlink_to(ROOT / "tools")
    if receipts:
        (root / "proof").symlink_to(ROOT / "proof")
    served = tmp_path / "served.txt"
    _executable(
        root / ".venv" / "bin" / "python",
        f"""#!/bin/sh
case "$1 $2" in
  "-m approval_gate.runtime") exit 0 ;;
  "-m approval_gate.serve") printf '%s\\n' "$@" > '{served}'; exit 0 ;;
esac
exec '{sys.executable}' "$@"
""",
    )
    bin_dir = tmp_path / "bin"
    _executable(bin_dir / "uv", "#!/bin/sh\nexit 0\n")
    _executable(bin_dir / "npm", '#!/bin/sh\n[ "$1" = run ] && mkdir -p dist\nexit 0\n')
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "TMPDIR": str(tmp_path)}
    done = subprocess.run(
        ["sh", str(root / "scripts" / "walkthrough.sh")], env=env, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return root, served.read_text(encoding="utf-8").split("\n") if served.exists() else []


def test_the_walkthrough_writes_the_proof_summary_from_the_committed_receipts(tmp_path: Path) -> None:
    root, served = run_walkthrough(tmp_path)
    assert (root / "web/dist/seed/v1/initial.json").is_file()
    summary = json.loads((root / PROOF).read_text(encoding="utf-8"))
    committed = sorted((ROOT / "proof" / "receipts").glob("*.json"))
    assert summary["schema"] == "approval-gate.proof.v1"
    assert summary["receipts"] == {"ci": len(committed), "not_ci": 0, "invalid": 0}
    assert summary["status"] == ("from CI receipts" if committed else "to be measured")
    assert "--web-dir" in served and served[served.index("--web-dir") + 1] == "web/dist"


def test_without_receipts_the_walkthrough_still_starts_and_writes_no_summary(tmp_path: Path) -> None:
    root, served = run_walkthrough(tmp_path, receipts=False)
    assert not (root / PROOF).exists() and "--web-dir" in served
