import json
from pathlib import Path

from approval_gate.seed import CLIENT_A
from approval_gate.seed.export import initial_view, main
from tests.helpers import new_ledger


def test_the_static_view_matches_what_a_new_sandbox_proposes(tmp_path: Path) -> None:
    view = initial_view()
    led = new_ledger(tmp_path, CLIENT_A)
    real = {a.action_id: (a.amount_cents, a.needs_person, a.line_id) for a in led.actions()}
    shown = {p["action_id"]: (p["amount_cents"], p["needs_person"], p["line_id"]) for p in view["example_proposals"]}
    assert shown == real
    assert "Demo · fictional client" in view["labels"] and "Example proposals" in view["labels"]
    text = json.dumps(view).lower()
    for claim in ("recorded", "verified", "measured", "live"):
        assert claim not in text


def test_the_export_command_writes_and_exits_nonzero_on_bad_use(tmp_path: Path) -> None:
    assert main([str(tmp_path / "seed/v1/initial.json")]) == 0
    assert json.loads((tmp_path / "seed/v1/initial.json").read_text())["schema"] == "approval-gate.seed-view.v1"
    assert main([]) == 1
