"""API v1 contract (architecture section 7): routes, status codes, sessions and admission.

Workers here are the in-process stand-in (any system); real process control is the Linux kill-test matrix.
Project 12 will pin this contract and run its own consumer tests against it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from approval_gate import config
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


async def test_session_validation_for_nginx_auth_request(stack: Stack) -> None:
    assert (await stack.client.get("/internal/session/validate")).status_code == 401
    await stack.start()
    r = await stack.client.get("/internal/session/validate")
    assert r.status_code == 204 and len(r.headers["x-field-sandbox"]) == 64
    assert int(r.headers["x-field-lease"]) > 0
    assert stack.authority.active(0) == 1  # validation created nothing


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
    assert {a["state"] for a in rows} == {"Approved", "Waiting"}
    assert all(a["needs_person"] for a in waiting(rows))
    assert (await stack.get("/actions", params={"state": "Nope"})).status_code == 422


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


async def test_proof_of_work_above_the_watermark_and_queued_leases(
    make_stack: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "POW_BITS", config.Tunable("pow_bits", 8, "bits", "test"))
    a = await make_stack(demo_slots=1, name="pow")
    await a.start()
    assert (await a.post("/demo-lease")).status_code == 200  # the only demo slot
    b_client = httpx.AsyncClient(transport=a.client._transport, base_url="https://test.example")
    b = Stack(b_client, a.coordinator, a.authority, a.supervisor)
    await b.start()
    challenge = await b.post("/demo-lease")
    assert challenge.status_code == 401 and challenge.json()["error"] == "proof_of_work_required"
    c = challenge.json()["challenge"]
    wrong = await b.post("/demo-lease", headers={"X-Field-Proof": f"{c['nonce']}:not-it"})
    assert wrong.status_code == 401  # and that nonce is spent
    c = wrong.json()["challenge"]
    queued = await b.post("/demo-lease", headers={"X-Field-Proof": f"{c['nonce']}:{solve(c['nonce'], c['bits'])}"})
    assert queued.status_code == 202 and queued.json()["lease"]["state"] == "queued"
    await a.post("/worker/kill")  # frees the slot; the queued lease starts
    for _ in range(50):
        if (await b.get("/worker")).json()["worker"] is not None:
            break
        import asyncio

        await asyncio.sleep(0.01)
    assert (await b.get("/worker")).json()["lease"]["state"] == "active"
    await b_client.aclose()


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
