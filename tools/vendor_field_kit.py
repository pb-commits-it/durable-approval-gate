"""Copy field-kit modules into ``src/approval_gate/_vendor`` byte for byte, recording the source commit and hashes.

Until field-kit is published as a pinned dependency, this is how the service takes the kit's session/v1
authority without depending on a sibling checkout. ``VENDORED.json`` names the kit commit and each file's
SHA-256; a test fails if a vendored file is edited by hand.

Usage: ``python -m tools.vendor_field_kit <path to a field-kit git repository> <commit>``
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "src/approval_gate/_vendor"
FILES = {"python/fieldkit/session.py": "fieldkit_session.py"}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m tools.vendor_field_kit <field-kit repo> <commit>")
        return 1
    kit, commit = Path(args[0]), args[1]
    full = subprocess.run(
        ["git", "-C", str(kit), "rev-parse", "--verify", f"{commit}^{{commit}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    record: dict[str, object] = {"source": "field-kit", "commit": full, "files": {}}
    for src, dest in FILES.items():
        body = subprocess.run(["git", "-C", str(kit), "show", f"{full}:{src}"], capture_output=True, check=True).stdout
        (VENDOR / dest).write_bytes(body)
        record["files"][src] = {"to": f"src/approval_gate/_vendor/{dest}", "sha256": hashlib.sha256(body).hexdigest()}  # type: ignore[index]
    (VENDOR / "VENDORED.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    print(f"PASS: vendored {len(FILES)} file(s) from field-kit {full}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
