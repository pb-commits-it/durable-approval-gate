"""The console's committed copy of the static first view must be exactly what the export writes."""

import json
from pathlib import Path

from approval_gate.seed.export import initial_view

COPY = Path(__file__).resolve().parents[2] / "web/public/seed/v1/initial.json"


def test_the_console_copy_of_initial_json_equals_the_export() -> None:
    expected = json.dumps(initial_view(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    assert COPY.read_text(encoding="utf-8") == expected, (
        "web/public/seed/v1/initial.json is stale: run"
        " `uv run --locked python -m approval_gate.seed.export web/public/seed/v1/initial.json`"
    )
