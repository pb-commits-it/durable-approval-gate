"""API v1 contract (architecture section 7): routes, status codes, sessions and admission.

Workers here are the in-process stand-in (any system); real process control is the Linux kill-test matrix.
Project 12 will pin this contract and run its own consumer tests against it.
"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest

from approval_gate import config, db
from approval_gate import coordinator as coordinator_module
from approval_gate import pow as pow_module
from approval_gate.app import API, PREFIX
from tests.contract.conftest import ORIGIN, Stack

pytestmark = pytest.mark.asyncio


def waiting(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [a for a in actions if a["state"] == "Waiting"]


async def actions(s: Stack, **params: str) -> list[dict[str, Any]]:
    r = await s.get("/actions", params=params)
    assert r.status_code == 200, r.text
    rows: list[dict[str, Any]] = r.json()["actions"]
    return rows


# ---- no GET creates anything; sessions ------------------------------------------------------------------------


async def test_reads_without_a_session_allocate_nothing(stack: Stack) -> None:
    for path in ("/sandbox", "/actions", "/ledger", "/receipts", "/worker", "/events"):
        r = await stack.get(path)
        assert r.status_code == 401 and r.json()["error"] == "no_session", path
        assert r.headers["cache-control"] == "no-store"
    assert (await stack.client.get("/healthz")).status_code in (200, 503)
    assert stack.authority.active(0) == 0
    assert stack.coordinator.sandboxes() == []


async def test_minting_needs_the_exact_origin(stack: Stack) -> None:
    for origin in (None, "https://evil.example", ORIGIN + "/"):
        headers = {"Origin": origin} if origin else {}
        r = await stack.client.post("/session/", headers=headers)
        assert r.status_code == 403 and "set-cookie" not in r.headers
    assert stack.authority.active(0) == 0


async def test_minting_sets_a_strict_cookie_and_reuses_it(stack: Stack) -> None:
    r = await stack.client.post("/session/", headers={"Origin": ORIGIN})
    assert r.status_code == 201
    cookie = r.headers["set-cookie"]
    for part in ("Path=/", "Secure", "HttpOnly", "SameSite=Strict"):
        assert part in cookie
    assert "Domain" not in cookie
    again = await stack.client.post("/session/", headers={"Origin": ORIGIN})
    assert again.status_code == 200 and "set-cookie" not in again.headers


async def test_dropping_cookies_does_not_reset_the_address_budget(stack: Stack) -> None:
    for _ in range(config.MINT_PER_ADDRESS.value):
        stack.client.cookies.clear()
        assert (await stack.client.post("/session/", headers={"Origin": ORIGIN})).status_code == 201
    stack.client.cookies.clear()
    r = await stack.client.post("/session/", headers={"Origin": ORIGIN})
    assert r.status_code == 429 and r.json()["error"] == "address_budget_spent"


async def test_behind_nginx_the_address_comes_from_nginx_only(make_stack: Callable[..., Any]) -> None:
    s = await make_stack(forwarded=True)
    assert (await s.client.post("/session/", headers={"Origin": ORIGIN})).status_code == 400
    chain = {"Origin": ORIGIN, "X-Forwarded-For": "198.51.100.1, 203.0.113.9"}
    assert (await s.client.post("/session/", headers=chain)).status_code == 400  # never a client-built chain
    r = await s.client.post("/session/", headers={"Origin": ORIGIN, "X-Forwarded-For": "203.0.113.9"})
    assert r.status_code == 201


async def test_session_validation_for_nginx_auth_request(make_stack: Callable[..., Any]) -> None:
    s = await make_stack(forwarded=True, address="203.0.113.9")
    assert (await s.client.get("/internal/session/validate")).status_code == 401
    await s.start()
    r = await s.client.get("/internal/session/validate")
    assert r.status_code == 204 and len(r.headers["x-field-sandbox"]) == 64
    assert int(r.headers["x-field-lease"]) > 0
    assert s.authority.active(0) == 1  # validation created nothing


async def test_session_validation_exists_only_behind_nginx(stack: Stack) -> None:
    await stack.start()
    r = await stack.client.get("/internal/session/validate")
    assert r.status_code == 404 and r.json() == {"error": "not_found"}


# ---- sandbox ----------------------------------------------------------------------------------------------------


async def test_sandbox_lifecycle_and_origin_checks(stack: Stack) -> None:
    await stack.client.post("/session/", headers={"Origin": ORIGIN})
    assert (await stack.get("/sandbox")).status_code == 404
    assert (await stack.client.post(f"{API}/sandbox")).status_code == 403
    first = await stack.post("/sandbox")
    again = await stack.post("/sandbox")
    assert first.status_code == 201 and again.status_code == 200
    assert first.json()["sandbox_id"] == again.json()["sandbox_id"]
    view = (await stack.get("/sandbox")).json()
    assert view["generation"] == 1 and view["status"] == "open"
    assert view["policy"] == {"version": "v1", "threshold_cents": 50_000}


async def test_the_seeded_queue(stack: Stack) -> None:
    await stack.start()
    rows = await actions(stack)
    assert len(rows) == 11 and rows[0]["action_id"] == "A-1033"
    # The seed's policy approvals have settled before the sandbox is returned: every reader sees the same state.
    assert {a["state"] for a in rows} == {"Applied", "DomainConflict", "Waiting"}
    assert all(a["needs_person"] for a in waiting(rows))
    assert (await stack.get("/actions", params={"state": "Nope"})).status_code == 422


async def test_without_worker_control_the_seed_waits_and_the_sandbox_stays_open(
    make_stack: Callable[..., Any],
) -> None:
    s = await make_stack(pidfd=False)
    await s.start()
    rows = await actions(s)
    assert {a["state"] for a in rows} == {"Approved", "Waiting"}  # nothing settles where no worker can start
    await asyncio.sleep(0.05)
    view = (await s.get("/sandbox")).json()
    assert view["status"] == "open" and view["breaker"]["failures"] == 0
    created = await s.post("/actions", {"client_request_id": "click-m-0001", "run_id": "R-12", "step": 1})
    assert created.status_code == 201
    assert (await s.client.get("/healthz")).status_code == 200


async def test_query_parameters_are_validated(stack: Stack) -> None:
    await stack.start()
    for path, params in (
        ("/actions", {"generation": "0"}),
        ("/actions", {"generation": "-1"}),
        ("/ledger", {"after": "-1"}),
        ("/ledger", {"generation": "0"}),
        ("/receipts", {"generation": "-2"}),
        ("/events", {"after": "-1"}),
        ("/ledger", {"after": str(10**20)}),  # past SQLite's integers: refused, never a crash
        ("/actions", {"generation": str(2**63)}),
    ):
        r = await stack.get(path, params=params)
        assert r.status_code == 422 and r.json()["error"] == "invalid_request", (path, params)


# ---- proposals, approvals, rejections ---------------------------------------------------------------------------


async def test_proposal_from_an_example_run_and_its_retries(stack: Stack) -> None:
    await stack.start()
    body = {"client_request_id": "click-0001", "run_id": "R-12", "step": 1}
    first = await stack.post("/actions", body)
    retry = await stack.post("/actions", body)
    assert first.status_code == 201 and retry.status_code == 200
    assert first.json()["action"]["action_id"] == retry.json()["action"]["action_id"] == "A-1044"
    clash = await stack.post("/actions", {**body, "run_id": "R-13"})
    assert clash.status_code == 409 and clash.json()["error"] == "digest_mismatch"
    assert (
        await stack.post("/actions", {**body, "client_request_id": "click-0002", "run_id": "R-99"})
    ).status_code == 404
    assert (await stack.post("/actions", {"run_id": "R-12"})).status_code == 422
    big = await stack.client.post(
        f"{API}/actions",
        content=b"{" + b" " * 4096 + b"}",
        headers={"Origin": ORIGIN, "Content-Type": "application/json"},
    )
    assert big.status_code == 413


async def test_approval_and_its_status_codes(stack: Stack) -> None:
    await stack.start()
    a = waiting(await actions(stack))[0]
    body = {"generation": 1, "payload_digest": a["payload_digest"]}
    ok = await stack.post(f"/actions/{a['action_id']}/approve", body)
    assert ok.status_code == 200 and ok.json()["action"]["state"] == "Approved"
    repeat = await stack.post(f"/actions/{a['action_id']}/approve", body)
    assert repeat.status_code == 200 and repeat.json()["outcome"] == "repeat"
    bad = await stack.post(f"/actions/{a['action_id']}/approve", {**body, "payload_digest": "0" * 64})
    assert bad.status_code == 409 and bad.json()["error"] == "digest_mismatch"
    stale = await stack.post(f"/actions/{a['action_id']}/approve", {**body, "generation": 2})
    assert stale.status_code == 409 and stale.json()["error"] == "stale_generation"
    missing = await stack.post("/actions/A-9999/approve", body)
    assert missing.status_code == 404
    no_origin = await stack.client.post(f"{API}/actions/{a['action_id']}/approve", json=body)
    assert no_origin.status_code == 403


async def test_refusal_at_approval_reads_rejected_with_a_reason(stack: Stack) -> None:
    await stack.start()
    one = (await stack.post("/actions", {"client_request_id": "click-a-0001", "run_id": "R-12", "step": 1})).json()
    two = (await stack.post("/actions", {"client_request_id": "click-b-0001", "run_id": "R-12", "step": 1})).json()
    for item, expected in ((one, 200), (two, 409)):
        a = item["action"]
        r = await stack.post(
            f"/actions/{a['action_id']}/approve", {"generation": 1, "payload_digest": a["payload_digest"]}
        )
        assert r.status_code == expected
    refused = r.json()
    assert refused["error"] == "rejected" and refused["reason"] == "exceeds_refundable_amount"
    assert refused["action"]["state"] == "Rejected"


async def test_rejection_and_conflicting_decisions(stack: Stack) -> None:
    await stack.start()
    w = waiting(await actions(stack))
    r = await stack.post(f"/actions/{w[0]['action_id']}/reject", {"generation": 1})
    assert r.status_code == 200 and r.json()["action"]["state"] == "Rejected"
    again = await stack.post(
        f"/actions/{w[0]['action_id']}/approve", {"generation": 1, "payload_digest": w[0]["payload_digest"]}
    )
    assert again.status_code == 409 and again.json()["error"] == "conflicting_decision"
    await stack.post(
        f"/actions/{w[1]['action_id']}/approve", {"generation": 1, "payload_digest": w[1]["payload_digest"]}
    )
    late = await stack.post(f"/actions/{w[1]['action_id']}/reject", {"generation": 1})
    assert late.status_code == 409


# ---- reset and generations ----------------------------------------------------------------------------------------


async def test_reset_closes_the_old_generation_and_the_next_file_is_lazy(stack: Stack) -> None:
    await stack.start()
    w = waiting(await actions(stack))
    approved = w[0]
    await stack.post(
        f"/actions/{approved['action_id']}/approve", {"generation": 1, "payload_digest": approved["payload_digest"]}
    )
    r = await stack.post("/sandbox/reset")
    assert r.status_code == 202 and r.json()["status"] == "closing"
    sandbox_id = r.json()["sandbox_id"]
    await stack.coordinator.wait_closure(sandbox_id)
    late = await stack.post(
        f"/actions/{w[1]['action_id']}/approve", {"generation": 1, "payload_digest": w[1]["payload_digest"]}
    )
    assert late.status_code == 410 and late.json()["error"] == "generation_closed"
    view = (await stack.get("/sandbox")).json()
    assert view["generation"] == 2 and view["status"] == "open"
    assert (await stack.get("/actions")).json()["actions"] == []  # generation 2 has no file yet
    old = (await stack.get("/actions", params={"generation": "1"})).json()["actions"]
    states = {a["action_id"]: a["state"] for a in old}
    assert states[approved["action_id"]] == "Applied" and states[w[1]["action_id"]] == "Expired"
    created = await stack.post("/actions", {"client_request_id": "after-reset-01", "run_id": "R-13", "step": 1})
    assert created.status_code == 201 and created.json()["generation"] == 2


# ---- the crash demo -------------------------------------------------------------------------------------------------


async def test_lease_kill_restart_and_the_worker_view(stack: Stack) -> None:
    await stack.start()
    assert (await stack.post("/worker/kill")).json()["error"] == "no_active_lease"
    lease = await stack.post("/demo-lease")
    assert lease.status_code == 200 and lease.json()["worker"]["pid"] > 0
    ledger = (await stack.get("/ledger")).json()
    assert ledger["totals"]["receipts"] == {"applied": 5, "rejected_domain_conflict": 1}  # the seed's policy approvals
    kill = await stack.post("/worker/kill")
    assert kill.status_code == 202 and kill.json()["exit"]["signal"] == 9
    again = await stack.post("/worker/kill")
    assert again.status_code == 409 and again.json()["demo"] == "incomplete"
    a = waiting(await actions(stack))[0]
    await stack.post(f"/actions/{a['action_id']}/approve", {"generation": 1, "payload_digest": a["payload_digest"]})
    held = {x["action_id"]: x["state"] for x in await actions(stack)}
    assert held[a["action_id"]] == "Approved"
    restart = await stack.post("/worker/restart")
    assert restart.status_code == 202
    assert {x["action_id"]: x["state"] for x in await actions(stack)}[a["action_id"]] == "Applied"
    view = (await stack.get("/worker")).json()
    assert view["worker"]["pid"] == restart.json()["worker"]["pid"] and view["last_exit"]["exit_signal"] == 9
    receipts = (await stack.get("/receipts")).json()["receipts"]
    assert any(r["settlement_status"] == "rejected_domain_conflict" and r["action_id"] == "A-1039" for r in receipts)


async def test_without_pidfd_the_controls_say_they_need_linux(make_stack: Callable[..., Any]) -> None:
    s = await make_stack(pidfd=False)
    await s.start()
    for path in ("/demo-lease", "/worker/kill", "/worker/restart"):
        r = await s.post(path)
        assert r.status_code == 503 and r.json()["error"] == "worker_control_unavailable", path
    view = (await s.get("/worker")).json()
    assert view["controls"]["available"] is False and "Linux" in view["controls"]["detail"]


def solve(nonce: str, bits: int) -> str:
    i = 0
    while True:
        digest = hashlib.sha256(f"{nonce}:{i}".encode()).digest()
        if int.from_bytes(digest, "big") >> (256 - bits) == 0:
            return str(i)
        i += 1


def miss(nonce: str, bits: int) -> str:
    """A solution that certainly doesn't solve the challenge (a fixed wrong guess solves 1 time in 2**bits)."""
    i = 0
    while pow_module.solves(nonce, f"wrong-{i}", bits):
        i += 1
    return f"wrong-{i}"


def tunable(monkeypatch: pytest.MonkeyPatch, name: str, value: int) -> None:
    monkeypatch.setattr(config, name, config.Tunable(name.lower(), value, "test", "test"))


async def test_proof_of_work_above_the_watermark_and_queued_leases(
    make_stack: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tunable(monkeypatch, "POW_BITS", 8)
    host = await make_stack(demo_slots=1, forwarded=True, name="pow")
    a, b, c = host.visitor("198.51.100.7"), host.visitor("203.0.113.9"), host.visitor("192.0.2.33")
    for v in (a, b, c):
        await v.start()
    assert (await a.post("/demo-lease")).status_code == 200  # the only demo slot
    challenge = await b.post("/demo-lease")
    assert challenge.status_code == 401 and challenge.json()["error"] == "proof_of_work_required"
    ch = challenge.json()["challenge"]
    wrong = await b.post("/demo-lease", headers={"X-Field-Proof": f"{ch['nonce']}:{miss(ch['nonce'], ch['bits'])}"})
    assert wrong.status_code == 401  # and that nonce is spent
    ch = wrong.json()["challenge"]
    proof = {"X-Field-Proof": f"{ch['nonce']}:{solve(ch['nonce'], ch['bits'])}"}
    queued = await b.post("/demo-lease", headers=proof)
    assert queued.status_code == 202 and queued.json()["lease"]["state"] == "queued"
    replay = await b.post("/demo-lease")  # a replay of the queued request needs no new proof
    assert replay.status_code == 202 and replay.json()["lease"]["state"] == "queued"
    assert (await c.post("/demo-lease", headers=proof)).status_code == 401  # a solution works once
    # Killing a's worker frees no slot: a's lease still holds it, so a can restart and b keeps waiting.
    assert (await a.post("/worker/kill")).status_code == 202
    assert (await b.get("/worker")).json()["lease"]["state"] == "queued"
    assert (await a.post("/worker/restart")).status_code == 202
    assert (await c.post("/demo-lease")).status_code == 401  # occupancy counts leases, not live processes
    reset = await a.post("/sandbox/reset")  # ends a's lease; its slot goes to the queue
    await host.coordinator.wait_closure(reset.json()["sandbox_id"])
    view = (await b.get("/worker")).json()
    assert view["lease"]["state"] == "active" and view["worker"] is not None


async def test_a_solved_challenge_survives_a_refusal_for_another_reason(
    make_stack: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tunable(monkeypatch, "POW_BITS", 8)
    tunable(monkeypatch, "LEASE_QUEUE_MAX", 0)
    host = await make_stack(demo_slots=1, forwarded=True, name="pow2")
    a, b = host.visitor("198.51.100.7"), host.visitor("203.0.113.9")
    for v in (a, b):
        await v.start()
    assert (await a.post("/demo-lease")).status_code == 200
    ch = (await b.post("/demo-lease")).json()["challenge"]
    proof = {"X-Field-Proof": f"{ch['nonce']}:{solve(ch['nonce'], ch['bits'])}"}
    full = await b.post("/demo-lease", headers=proof)
    assert full.status_code == 429 and full.json()["error"] == "queue_full"
    tunable(monkeypatch, "LEASE_QUEUE_MAX", 1)
    assert (await b.post("/demo-lease", headers=proof)).status_code == 202  # the same solution still counts


# ---- budgets: what one source can take ---------------------------------------------------------------------------


async def test_rotating_cookies_does_not_buy_more_demo_leases(
    make_stack: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tunable(monkeypatch, "POW_WATERMARK", 1_000)
    host = await make_stack(forwarded=True, name="rotate")
    first, second = host.visitor("203.0.113.9"), host.visitor("203.0.113.9")  # one address, two cookie jars
    for v in (first, second):
        await v.start()
    assert (await first.post("/demo-lease")).status_code == 200
    r = await second.post("/demo-lease")
    assert r.status_code == 429 and r.json()["error"] == "address_lease_budget"
    neighbour, third = host.visitor("203.0.113.10"), host.visitor("203.0.113.11")  # the same /24
    for v in (neighbour, third):
        await v.start()
    assert (await neighbour.post("/demo-lease")).status_code == 200
    r = await third.post("/demo-lease")
    assert r.status_code == 429 and r.json()["error"] == "prefix_lease_budget"
    elsewhere = host.visitor("198.51.100.7")
    await elsewhere.start()
    assert (await elsewhere.post("/demo-lease")).status_code == 200
    assert host.coordinator.lease_occupancy() == 75  # three of four slots, one per source budget


async def test_the_lease_queue_is_bounded(make_stack: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> None:
    tunable(monkeypatch, "POW_WATERMARK", 1_000)
    tunable(monkeypatch, "LEASE_QUEUE_MAX", 1)
    host = await make_stack(demo_slots=1, forwarded=True, name="queue")
    a, b, c = host.visitor("198.51.100.7"), host.visitor("203.0.113.9"), host.visitor("192.0.2.33")
    for v in (a, b, c):
        await v.start()
    assert (await a.post("/demo-lease")).status_code == 200
    assert (await b.post("/demo-lease")).status_code == 202
    r = await c.post("/demo-lease")
    assert r.status_code == 429 and r.json()["error"] == "queue_full"


async def test_proposals_per_generation_are_bounded(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    tunable(monkeypatch, "ACTIONS_PER_GENERATION", 12)  # the seed's 11 and one more
    await stack.start()
    body = {"client_request_id": "click-n-0001", "run_id": "R-12", "step": 1}
    assert (await stack.post("/actions", body)).status_code == 201
    r = await stack.post("/actions", {**body, "client_request_id": "click-n-0002"})
    assert r.status_code == 429 and r.json()["error"] == "action_budget"
    assert (await stack.post("/actions", body)).status_code == 200  # a retry is still answered


async def test_resets_per_sandbox_are_bounded(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    tunable(monkeypatch, "GENERATIONS_PER_SANDBOX", 2)
    await stack.start()
    r = await stack.post("/sandbox/reset")
    assert r.status_code == 202
    await stack.coordinator.wait_closure(r.json()["sandbox_id"])
    again = await stack.post("/sandbox/reset")
    assert again.status_code == 429 and again.json()["error"] == "generation_budget"


async def test_live_sandboxes_are_bounded(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    tunable(monkeypatch, "SANDBOXES_LIVE", 1)
    await stack.start()
    other = stack.visitor()
    assert (await other.client.post("/session/", headers={"Origin": ORIGIN})).status_code == 201
    r = await other.post("/sandbox")
    assert r.status_code == 429 and r.json()["error"] == "sandbox_budget"
    assert (await stack.post("/sandbox")).status_code == 200  # the sandbox that exists is still returned


async def test_restarts_per_lease_are_bounded(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    tunable(monkeypatch, "RESTARTS_PER_LEASE", 2)
    await stack.start()
    assert (await stack.post("/demo-lease")).status_code == 200  # start 1
    assert (await stack.post("/worker/kill")).status_code == 202
    assert (await stack.post("/worker/restart")).status_code == 202  # start 2
    assert (await stack.post("/worker/kill")).status_code == 202
    r = await stack.post("/worker/restart")
    assert r.status_code == 429 and r.json()["error"] == "restart_budget" and r.json()["demo"] == "incomplete"


# ---- everything else -------------------------------------------------------------------------------------------------


async def test_config_is_read_only_and_labels_what_is_to_be_measured(stack: Stack) -> None:
    body = (await stack.get("/config")).json()
    assert body["threshold_cents"] == 50_000 and body["read_only"] is True
    measured = {t["name"]: t["to_be_measured"] for t in body["tunables"]}
    assert measured["breaker_failures"] is True and measured["event_detail_bytes"] is False


async def test_unknown_routes_are_json_404s(stack: Stack) -> None:
    for path in (f"{API}/nope", "/nope", f"{PREFIX}/api/v2/x"):
        r = await stack.client.get(path)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}, path


async def test_health_names_no_identifiers(stack: Stack) -> None:
    await stack.start()
    r = await stack.client.get("/healthz")
    assert r.headers["cache-control"] == "no-store"
    assert "sbx-" not in r.text and "field_visitor" not in r.text
    assert set(r.json()) == {"status", "checks"}


async def test_health_reads_state_on_the_right_thread(stack: Stack) -> None:
    await stack.start()
    body = (await stack.client.get("/healthz")).json()
    assert body["checks"]["storage"] == "ok" and body["checks"]["sandboxes_open"] == 1


async def test_a_quarantined_sandbox_refuses_reset_and_mutations(stack: Stack) -> None:
    await stack.start()
    sandbox_id = (await stack.get("/sandbox")).json()["sandbox_id"]
    stack.coordinator._quarantine(sandbox_id, "test")
    r = await stack.post("/sandbox/reset")
    assert r.status_code == 409 and r.json()["error"] == "quarantined"
    assert (
        await stack.post("/actions", {"client_request_id": "click-q-0001", "run_id": "R-12", "step": 1})
    ).status_code == 409
    health = await stack.client.get("/healthz")
    assert health.status_code == 503 and health.json()["checks"]["quarantined"] == 1


# ---- decisions need admission and the active generation ----------------------------------------------------------


def set_status(s: Stack, sandbox_id: str, status: str) -> None:
    with s.coordinator._write() as c:
        c.execute("UPDATE sandbox SET status = ? WHERE sandbox_id = ?", (status, sandbox_id))


@pytest.mark.parametrize(
    ("status", "code", "error"),
    [
        ("quarantined", 409, "quarantined"),
        ("breaker_open", 409, "breaker_open"),
        ("closing", 409, "closing"),
        ("inactive", 410, "sandbox_expired"),
    ],
)
async def test_decisions_need_an_admitting_sandbox(stack: Stack, status: str, code: int, error: str) -> None:
    await stack.start()
    sandbox_id = (await stack.get("/sandbox")).json()["sandbox_id"]
    w = waiting(await actions(stack))
    before = {a["action_id"]: a["state"] for a in await actions(stack)}
    set_status(stack, sandbox_id, status)
    approve = await stack.post(
        f"/actions/{w[0]['action_id']}/approve", {"generation": 1, "payload_digest": w[0]["payload_digest"]}
    )
    reject = await stack.post(f"/actions/{w[1]['action_id']}/reject", {"generation": 1})
    for r in (approve, reject):
        assert r.status_code == code and r.json()["error"] == error
    assert {a["action_id"]: a["state"] for a in await actions(stack)} == before  # nothing changed on disk


async def test_a_visitor_past_the_deadline_cannot_decide(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    await stack.start()
    w = waiting(await actions(stack))[0]
    monkeypatch.setattr(coordinator_module, "utc_now", lambda: "2999-01-01T00:00:00.000000Z")
    r = await stack.post(f"/actions/{w['action_id']}/approve", {"generation": 1, "payload_digest": w["payload_digest"]})
    assert r.status_code == 410 and r.json()["error"] == "sandbox_expired"


async def test_decisions_on_another_generation(stack: Stack) -> None:
    await stack.start()
    w = waiting(await actions(stack))
    r = await stack.post("/sandbox/reset")
    await stack.coordinator.wait_closure(r.json()["sandbox_id"])
    old = await stack.post(f"/actions/{w[0]['action_id']}/reject", {"generation": 1})
    assert old.status_code == 410 and old.json()["error"] == "generation_closed"
    ahead = await stack.post(
        f"/actions/{w[0]['action_id']}/approve", {"generation": 5, "payload_digest": w[0]["payload_digest"]}
    )
    assert ahead.status_code == 409 and ahead.json()["error"] == "stale_generation"


# ---- the error contract ----------------------------------------------------------------------------------------------


async def test_a_streamed_body_over_the_limit_is_413(stack: Stack) -> None:
    await stack.start()

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(3):
            yield b" " * 1_000

    r = await stack.client.post(
        f"{API}/actions", content=chunks(), headers={"Origin": ORIGIN, "Content-Type": "application/json"}
    )
    assert r.status_code == 413 and r.json()["error"] == "body_too_large"
    assert r.headers["cache-control"] == "no-store"


async def test_more_than_one_content_length_is_refused(stack: Stack) -> None:
    app = stack.client._transport.app  # type: ignore[attr-defined]
    sent: list[dict[str, Any]] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": f"{API}/actions",
        "raw_path": f"{API}/actions".encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test.example"), (b"content-length", b"4000"), (b"content-length", b"2")],
        "client": ("127.0.0.1", 1),
        "server": ("test.example", 443),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    assert sent[0]["status"] == 400


async def test_an_unusable_forwarded_address_is_400_json(make_stack: Callable[..., Any]) -> None:
    s = await make_stack(forwarded=True, address="203.0.113.9")
    await s.start()
    r = await s.post("/demo-lease", headers={"X-Forwarded-For": "not-an-ip"})
    assert r.status_code == 400 and r.json() == {"error": "unusable_network_identity"}
    assert r.headers["cache-control"] == "no-store"


async def test_a_storage_failure_is_503_json(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    await stack.start()

    def broken(*a: object) -> None:
        raise db.StorageError("the disk went away")

    monkeypatch.setattr(stack.coordinator, "sandbox_by_session", broken)
    r = await stack.get("/sandbox")
    assert r.status_code == 503 and r.json()["error"] == "storage_unavailable"
    assert r.headers["cache-control"] == "no-store"


async def test_health_checks_the_session_authority(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await stack.client.get("/healthz")).json()["checks"]["sessions"] == "ok"

    def broken(*a: object) -> None:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(stack.authority, "validate", broken)
    r = await stack.client.get("/healthz")
    assert r.status_code == 503 and r.json()["checks"]["sessions"] == "unavailable"


# ---- concurrency: requests that arrive together ----------------------------------------------------------------------


async def test_a_burst_of_lease_requests_from_one_address_gets_one_lease(
    make_stack: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tunable(monkeypatch, "POW_WATERMARK", 1_000)
    host = await make_stack(forwarded=True, spawn_delay_s=0.02, name="burst")
    visitors = [host.visitor("203.0.113.9") for _ in range(6)]  # one address, six cookie jars
    for v in visitors:
        await v.start()
    results = await asyncio.gather(*(v.post("/demo-lease") for v in visitors))
    assert sorted(r.status_code for r in results) == [200, 429, 429, 429, 429, 429]
    assert {r.json()["error"] for r in results if r.status_code == 429} == {"address_lease_budget"}


async def test_a_burst_of_lease_requests_cannot_skip_the_proof_of_work(make_stack: Callable[..., Any]) -> None:
    host = await make_stack(forwarded=True, spawn_delay_s=0.02, name="burst-pow")  # 4 slots, watermark 50%
    visitors = [host.visitor(a) for a in ("198.51.100.7", "203.0.113.9", "192.0.2.33", "100.64.0.1")]
    for v in visitors:
        await v.start()
    results = await asyncio.gather(*(v.post("/demo-lease") for v in visitors))
    assert sorted(r.status_code for r in results) == [200, 200, 401, 401]  # 0% and 25% free; 50% needs proof


async def test_a_queued_request_replayed_on_a_closed_sandbox_is_refused(
    make_stack: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tunable(monkeypatch, "POW_WATERMARK", 1_000)
    host = await make_stack(demo_slots=1, forwarded=True, name="replay")
    a, b = host.visitor("198.51.100.7"), host.visitor("203.0.113.9")
    for v in (a, b):
        await v.start()
    assert (await a.post("/demo-lease")).status_code == 200
    assert (await b.post("/demo-lease")).status_code == 202
    set_status(host, (await b.get("/sandbox")).json()["sandbox_id"], "breaker_open")
    r = await b.post("/demo-lease")
    assert r.status_code == 409 and r.json()["error"] == "breaker_open"


async def test_a_second_request_during_creation_waits_for_it(make_stack: Callable[..., Any]) -> None:
    s = await make_stack(spawn_delay_s=0.05, name="slow")  # the seed's drain takes a while to start
    assert (await s.client.post("/session/", headers={"Origin": ORIGIN})).status_code == 201
    first = asyncio.create_task(s.post("/sandbox"))
    for _ in range(500):
        if s.coordinator.sandboxes():
            break
        await asyncio.sleep(0.001)
    second, listing = await asyncio.gather(s.post("/sandbox"), s.get("/actions"))
    assert (await first).status_code == 201 and second.status_code == 200
    assert listing.status_code == 200
    assert {a["state"] for a in listing.json()["actions"]} == {"Applied", "DomainConflict", "Waiting"}


async def test_two_restarts_at_once_start_one_worker(make_stack: Callable[..., Any]) -> None:
    s = await make_stack(spawn_delay_s=0.02, name="restarts")
    await s.start()
    assert (await s.post("/demo-lease")).status_code == 200
    assert (await s.post("/worker/kill")).status_code == 202
    one, two = await asyncio.gather(s.post("/worker/restart"), s.post("/worker/restart"))
    assert sorted((one.status_code, two.status_code)) == [202, 409]
    refused = one if one.status_code == 409 else two
    assert refused.json()["error"] == "worker_already_running"


async def test_a_content_length_that_is_not_a_number_is_400(stack: Stack) -> None:
    app = stack.client._transport.app  # type: ignore[attr-defined]
    sent: list[dict[str, Any]] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": f"{API}/actions",
        "raw_path": f"{API}/actions".encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test.example"), (b"content-length", b"-5")],
        "client": ("127.0.0.1", 1),
        "server": ("test.example", 443),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    assert sent[0]["status"] == 400


async def test_a_session_registry_failure_is_503_json(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    await stack.start()

    def broken(*a: object) -> None:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(stack.authority, "validate", broken)
    r = await stack.get("/sandbox")
    assert r.status_code == 503 and r.json()["error"] == "storage_unavailable"
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("slots", [1, 4])
async def test_a_double_submitted_lease_request_starts_one_lease(
    make_stack: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, slots: int
) -> None:
    tunable(monkeypatch, "POW_WATERMARK", 1_000)
    s = await make_stack(demo_slots=slots, spawn_delay_s=0.02, name=f"double-{slots}")
    await s.start()
    one, two = await asyncio.gather(s.post("/demo-lease"), s.post("/demo-lease"))
    assert sorted((one.status_code, two.status_code)) == [200, 409]
    refused = one if one.status_code == 409 else two
    assert refused.json()["error"] == "lease_already_active"
    view = (await s.get("/worker")).json()
    assert view["lease"]["state"] == "active" and view["worker"] is not None
    assert (await s.post("/worker/kill")).status_code == 202  # the visitor still owns the worker that started


async def test_replaying_a_queued_request_spends_no_proof(
    make_stack: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    tunable(monkeypatch, "POW_BITS", 8)
    host = await make_stack(demo_slots=1, forwarded=True, name="replay-proof")
    a, b, c = host.visitor("198.51.100.7"), host.visitor("203.0.113.9"), host.visitor("192.0.2.33")
    for v in (a, b, c):
        await v.start()
    assert (await a.post("/demo-lease")).status_code == 200
    ch = (await b.post("/demo-lease")).json()["challenge"]
    first = {"X-Field-Proof": f"{ch['nonce']}:{solve(ch['nonce'], ch['bits'])}"}
    assert (await b.post("/demo-lease", headers=first)).status_code == 202  # queued, proof spent
    ch = (await c.post("/demo-lease")).json()["challenge"]
    second = {"X-Field-Proof": f"{ch['nonce']}:{solve(ch['nonce'], ch['bits'])}"}
    replay = await b.post("/demo-lease", headers=second)  # b's replay carries c's proof
    assert replay.status_code == 202 and replay.json()["lease"]["state"] == "queued"
    assert (await c.post("/demo-lease", headers=second)).status_code == 202  # the replay didn't spend it
