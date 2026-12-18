import hashlib
import json
from pathlib import Path

VENDOR = Path(__file__).resolve().parents[2] / "src/approval_gate/_vendor"


def test_vendored_files_match_their_recorded_hashes() -> None:
    record = json.loads((VENDOR / "VENDORED.json").read_text())
    assert record["source"] == "field-kit" and len(record["commit"]) == 40
    for spec in record["files"].values():
        body = (VENDOR.parents[2] / spec["to"]).read_bytes()
        assert hashlib.sha256(body).hexdigest() == spec["sha256"], spec["to"]
