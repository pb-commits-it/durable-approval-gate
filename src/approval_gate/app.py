"""API v1 (architecture section 7): routes, status codes, sessions, admission and the event stream.

Base: ``/support/durable-approval-gate/api/v1/``. Every response is ``Cache-Control: no-store``. Mutations need
the exact ``Origin`` and a bounded JSON body. Unknown routes return a JSON 404, never HTML. No ``GET`` creates
anything: sessions are minted only by ``POST /session/`` and sandboxes only by ``POST api/v1/sandbox``.

Annotations here are evaluated eagerly (no ``from __future__ import annotations``): FastAPI reads the dependency
aliases defined inside ``create_app`` from them.
"""

import asyncio
import ipaddress
import json
import shutil
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import config, db, ledger
from .coordinator import AdmissionRefused, BudgetSpent, Coordinator, LeaseRefused, ProofRequired, Sandbox
from .health import Health
from .pow import Challenge, Challenges
from .session import COOKIE, Refused, RegistryBusy, SessionAuthority, now_ms
from .supervisor import ExitNotObserved, NoLiveWorker, PidfdUnavailable, SlotsFull, SupervisorError

PREFIX = "/support/durable-approval-gate"
API = f"{PREFIX}/api/v1"
NO_STORE = {"Cache-Control": "no-store"}
INT64_MAX = 2**63 - 1
"""SQLite's largest integer: every integer query parameter is bounded by it, so none overflows a query."""


class ApiError(Exception):
    def __init__(self, status: int, error: str, detail: str | None = None, **extra: Any) -> None:
        super().__init__(error)
        self.status, self.error, self.detail, self.extra = status, error, detail, extra


def error_response(status: int, error: str, detail: str | None = None, **extra: Any) -> JSONResponse:
    body: dict[str, Any] = {"error": error}
    if detail:
        body["detail"] = detail
    body.update(extra)
    return JSONResponse(body, status_code=status, headers=NO_STORE)


@dataclass
class Settings:
    origin: str
    trust_forwarded_address: bool = False
    """True only behind nginx on the Unix socket: nginx overwrites ``X-Forwarded-For`` with its peer address."""
    web_dir: Path | None = None
    """Serve the static console and seed from here (local runs). In production nginx serves them."""
    pidfd_available: bool = True


@dataclass
class Streams:
    total: int = 0
    by_session: dict[str, int] = field(default_factory=dict)


@dataclass
class Stopping:
    """Set when the server begins to stop (from its signal handler, so a plain flag): open event streams end."""

    requested: bool = False


class _Stream(StreamingResponse):
    """A streaming response that always gives back its stream slot, even if it ends before its first chunk."""

    def __init__(self, content: AsyncIterator[bytes], release: Callable[[], None], **kw: Any) -> None:
        super().__init__(content, **kw)
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


class BodyLimit:
    """Read the whole request body, bounded, before the app sees it: over the limit is 413, whether the size was
    declared or the body was streamed. More than one ``Content-Length`` is refused outright."""

    def __init__(self, app: ASGIApp, limit: int) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        lengths = [v for k, v in scope.get("headers") or [] if k == b"content-length"]
        if len(lengths) > 1:
            await error_response(400, "invalid_request", "more than one Content-Length")(scope, receive, send)
            return
        too_large = error_response(413, "body_too_large", f"at most {self.limit} bytes")
        if lengths and not (lengths[0].isdigit() and lengths[0].isascii()):
            await error_response(400, "invalid_request", "Content-Length is not a number")(scope, receive, send)
            return
        if lengths and int(lengths[0]) > self.limit:
            await too_large(scope, receive, send)
            return
        chunks: list[bytes] = []
        seen = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return  # the client went away before sending its body
            chunk = message.get("body", b"")
            seen += len(chunk)
            if seen > self.limit:
                await too_large(scope, receive, send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()  # after the body: only the disconnect, which event streams wait for

        await self.app(scope, replay, send)


# ---- request bodies ------------------------------------------------------------------------------------------------


class ProposeBody(BaseModel):
    client_request_id: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_:\-]+$")
    run_id: str = Field(min_length=1, max_length=16, pattern=r"^R-[0-9]{2,4}$")
    step: int = Field(ge=1, le=64)


class ApproveBody(BaseModel):
    generation: int = Field(ge=1)
    payload_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class RejectBody(BaseModel):
    generation: int = Field(ge=1)


# ---- the app -------------------------------------------------------------------------------------------------------


def create_app(
    settings: Settings,
    coordinator: Coordinator,
    authority: SessionAuthority,
    health: Health,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    challenges = Challenges(config.POW_BITS.value)
    streams = Streams()
    stopping = app.state.stopping = Stopping()

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status, exc.error, exc.detail, **exc.extra)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            return error_response(404, "not_found")
        if exc.status_code == 405:
            return error_response(405, "method_not_allowed")
        return error_response(exc.status_code, "http_error", str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [".".join(str(p) for p in e.get("loc", ())) for e in exc.errors()]
        return error_response(422, "invalid_request", "check these fields", fields=fields)

    @app.exception_handler(db.LockTimeout)
    async def _busy(request: Request, exc: db.LockTimeout) -> JSONResponse:
        return error_response(503, "busy_retry", "nothing was acknowledged; retry", retryable=True)

    @app.exception_handler(db.StorageError)
    async def _storage(request: Request, exc: db.StorageError) -> JSONResponse:
        return error_response(503, "storage_unavailable", "nothing was acknowledged", retryable=False)

    @app.exception_handler(sqlite3.DatabaseError)
    async def _registry_storage(request: Request, exc: sqlite3.DatabaseError) -> JSONResponse:
        # The session registry is the kit's own SQLite file; its errors arrive unwrapped.
        return error_response(503, "storage_unavailable", "nothing was acknowledged", retryable=False)

    @app.exception_handler(RegistryBusy)
    async def _registry_busy(request: Request, exc: RegistryBusy) -> JSONResponse:
        return error_response(503, "busy_retry", "nothing was issued; retry", retryable=True)

    @app.exception_handler(Refused)
    async def _refused(request: Request, exc: Refused) -> JSONResponse:
        return error_response(exc.status, exc.reason)

    @app.exception_handler(BudgetSpent)
    async def _budget(request: Request, exc: BudgetSpent) -> JSONResponse:
        return error_response(429, exc.reason)

    @app.middleware("http")
    async def _no_store(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        if request.url.path.startswith((API, "/session/", "/healthz", "/internal/")):
            response.headers["Cache-Control"] = "no-store"
        return response

    # ---- dependencies ----------------------------------------------------------------------------------------
    # All async: they run on the event loop's thread, which owns the coordinator's SQLite connection.

    async def client_address(request: Request) -> str:
        if settings.trust_forwarded_address:
            # nginx overwrites X-Forwarded-For with its peer ($remote_addr): exactly one address, never a chain.
            addr = request.headers.get("x-forwarded-for", "").strip()
        else:
            addr = request.client.host if request.client is not None else ""
        try:
            return str(ipaddress.ip_address(addr))
        except ValueError:
            raise ApiError(400, "unusable_network_identity") from None

    async def exact_origin(request: Request) -> None:
        if request.headers.get("origin") != settings.origin:
            raise ApiError(403, "origin_not_allowed")

    async def session_hash(request: Request) -> str:
        found = authority.validate(request.cookies.get(COOKIE), now_ms())
        if found is None:
            raise ApiError(401, "no_session", "start the demo to get a visitor session")
        return found

    async def current_sandbox(session: Annotated[str, Depends(session_hash)]) -> Sandbox:
        sandbox = coordinator.sandbox_by_session(session)
        if sandbox is None:
            raise ApiError(404, "no_sandbox")
        return sandbox

    Origin = Annotated[None, Depends(exact_origin)]
    Session = Annotated[str, Depends(session_hash)]
    Current = Annotated[Sandbox, Depends(current_sandbox)]
    Address = Annotated[str, Depends(client_address)]

    def refusal(exc: AdmissionRefused) -> ApiError:
        if exc.reason == "expired":
            return ApiError(410, "sandbox_expired")
        details = {
            "closing": "closing; finishing accepted actions",
            "breaker_open": "this sandbox's drain is failing; its accepted work is kept",
            "quarantined": "this sandbox is closed for a person to check; its files are kept",
        }
        return ApiError(409, exc.reason, details.get(exc.reason))

    async def admitted(sandbox: Sandbox) -> int:
        try:
            return await coordinator.admit_mutation(sandbox)
        except AdmissionRefused as exc:
            raise refusal(exc) from exc

    async def decidable(sandbox: Sandbox, generation: int) -> Path:
        """Admission for a decision on an existing action: the sandbox must admit work and ``generation`` must be
        the active one. An older generation is closed (410); one that doesn't exist yet is stale (409)."""
        try:
            current = coordinator.check_admission(sandbox)
        except AdmissionRefused as exc:
            raise refusal(exc) from exc
        if generation < current.active_generation:
            raise ApiError(410, "generation_closed", f"generation {generation} is closed")
        path = None
        if generation == current.active_generation:
            path = await coordinator.materialized(current.sandbox_id, generation)
        if path is None:
            raise ApiError(409, "stale_generation", f"generation {generation} has no ledger here")
        return path

    def chosen(sandbox: Sandbox, generation: int | None) -> int:
        return sandbox.active_generation if generation is None else generation

    def with_ledger(path: Path, fn: Callable[[ledger.Ledger], Any]) -> Awaitable[Any]:
        def run() -> Any:
            with ledger.Ledger.open(path) as led:
                return fn(led)

        return asyncio.to_thread(run)

    def sandbox_view(s: Sandbox) -> dict[str, Any]:
        lease = coordinator.lease(s.sandbox_id)
        breaker = coordinator.breaker(s.sandbox_id)
        return {
            "sandbox_id": s.sandbox_id,
            "generation": s.active_generation,
            "status": s.status,
            "admission": "open" if s.status == "open" else s.status,
            "visitor_deadline": s.visitor_deadline,
            "breaker": {"failures": breaker["failures"], "opened_at": breaker["opened_at"]},
            "lease": None
            if lease is None
            else {"state": lease.state, "deadline": lease.deadline, "generation": lease.generation},
            "policy": {"version": config.POLICY_VERSION, "threshold_cents": config.THRESHOLD_CENTS},
        }

    def action_view(a: ledger.Action) -> dict[str, Any]:
        return asdict(a)

    # ---- session ---------------------------------------------------------------------------------------------

    @app.post("/session/")
    async def mint(request: Request, address: Address) -> Response:
        # Minting commits with a full sync: run it in a thread, not on the loop (the authority holds its own lock).
        minted = await asyncio.to_thread(
            authority.mint,
            origin=request.headers.get("origin"),
            address=address,
            presented=request.cookies.get(COOKIE),
            now_ms=now_ms(),
        )
        body = {"expires_ms": minted.expires_ms, "created": minted.created}
        response = JSONResponse(body, status_code=201 if minted.created else 200, headers=NO_STORE)
        if minted.token is not None:
            response.headers["Set-Cookie"] = authority.cookie(minted.token)
        return response

    @app.get("/internal/session/validate")
    async def session_validate(request: Request) -> Response:
        """nginx's ``auth_request`` target (an ``internal`` location there). 204 with the visitor's anonymous
        session identity and its expiry for the destination service, or 401. It never creates anything.

        It exists only behind nginx, where only nginx can reach the socket; a loopback run answers 404."""
        if not settings.trust_forwarded_address:
            raise ApiError(404, "not_found")
        found = authority.session(request.cookies.get(COOKIE), now_ms())  # hash and expiry in one read
        if found is None:
            return Response(status_code=401, headers=NO_STORE)
        digest, expires = found
        headers = {**NO_STORE, "X-Field-Sandbox": digest, "X-Field-Lease": str(expires)}
        return Response(status_code=204, headers=headers)

    # ---- sandbox ---------------------------------------------------------------------------------------------

    @app.post(f"{API}/sandbox")
    async def create_sandbox(_: Origin, session: Session) -> JSONResponse:
        existing = coordinator.sandbox_by_session(session)
        if existing is None:
            free_mib = shutil.disk_usage(coordinator.root).free // (1024 * 1024)
            if free_mib < config.DISK_HIGH_WATER.value:
                raise ApiError(503, "high_water", "the service is refusing new sandboxes for now", retryable=True)
        sandbox, created = await coordinator.create_sandbox(session)
        return JSONResponse(sandbox_view(sandbox), status_code=201 if created else 200, headers=NO_STORE)

    @app.get(f"{API}/sandbox")
    async def get_sandbox(sandbox: Current) -> dict[str, Any]:
        return sandbox_view(sandbox)

    @app.post(f"{API}/sandbox/reset")
    async def reset(_: Origin, sandbox: Current) -> JSONResponse:
        if sandbox.status in ("breaker_open", "quarantined"):
            raise refusal(AdmissionRefused(sandbox.status))
        if sandbox.status == "inactive":
            raise ApiError(410, "sandbox_expired")
        try:
            closure_id = await coordinator.request_closure(sandbox.sandbox_id, "reset")
        except AdmissionRefused as exc:
            raise refusal(exc) from exc
        after = coordinator.sandbox(sandbox.sandbox_id)
        assert after is not None
        return JSONResponse({"closure_id": closure_id, **sandbox_view(after)}, status_code=202, headers=NO_STORE)

    # ---- actions -----------------------------------------------------------------------------------------------

    @app.get(f"{API}/actions")
    async def list_actions(
        sandbox: Current,
        state: str | None = None,
        cursor: str | None = None,
        generation: Annotated[int | None, Query(ge=1, le=INT64_MAX)] = None,
    ) -> dict[str, Any]:
        if state is not None and state not in ledger.STATES:
            raise ApiError(422, "invalid_request", "unknown state", fields=["state"])
        g = chosen(sandbox, generation)
        path = await coordinator.materialized(sandbox.sandbox_id, g)
        if path is None:
            return {"sandbox_id": sandbox.sandbox_id, "generation": g, "actions": [], "next_cursor": None}
        page = await with_ledger(path, lambda led: led.actions(state=state, after=cursor))
        nxt = page[-1].action_id if len(page) == config.READ_PAGE_LIMIT.value else None
        return {
            "sandbox_id": sandbox.sandbox_id,
            "generation": g,
            "actions": [action_view(a) for a in page],
            "next_cursor": nxt,
        }

    @app.post(f"{API}/actions")
    async def propose(body: ProposeBody, _: Origin, sandbox: Current) -> JSONResponse:
        g = await admitted(sandbox)
        run = coordinator.seed.visitor_run(body.run_id, body.step)
        if run is None:
            raise ApiError(404, "unknown_run", "no example run with that id and step")
        p = ledger.Proposal(
            body.client_request_id,
            run.run_id,
            run.ticket_id,
            run.operation,
            run.account_id,
            run.line_id,
            run.amount_cents,
        )
        try:
            action, created = await with_ledger(
                coordinator.ledger_path(sandbox.sandbox_id, g),
                lambda led: led.propose(p, now=ledger.utc_now(), max_actions=config.ACTIONS_PER_GENERATION.value),
            )
        except ledger.ActionBudget as exc:
            raise ApiError(429, "action_budget", str(exc)) from exc
        except ledger.DigestMismatch as exc:
            raise ApiError(409, "digest_mismatch", str(exc)) from exc
        except (ledger.GenerationClosed, ledger.DeadlinePassed) as exc:
            raise ApiError(410, exc.code, str(exc)) from exc
        if action.state == "Approved":
            coordinator.wake(sandbox)
        body_out = {"sandbox_id": sandbox.sandbox_id, "generation": g, "action": action_view(action)}
        return JSONResponse(body_out, status_code=201 if created else 200, headers=NO_STORE)

    @app.post(f"{API}/actions/{{action_id}}/approve")
    async def approve(action_id: str, body: ApproveBody, _: Origin, sandbox: Current) -> JSONResponse:
        path = await decidable(sandbox, body.generation)
        try:
            decision = await with_ledger(
                path,
                lambda led: led.approve(
                    action_id, generation=body.generation, payload_digest=body.payload_digest, now=ledger.utc_now()
                ),
            )
        except ledger.NotFound as exc:
            raise ApiError(404, "not_found", str(exc)) from exc
        except ledger.DigestMismatch as exc:
            raise ApiError(409, "digest_mismatch", str(exc)) from exc
        except ledger.StaleGeneration as exc:
            raise ApiError(409, "stale_generation", str(exc)) from exc
        except ledger.ConflictingDecision as exc:
            raise ApiError(409, "conflicting_decision", str(exc)) from exc
        except (ledger.GenerationClosed, ledger.DeadlinePassed) as exc:
            raise ApiError(410, exc.code, str(exc)) from exc
        a = decision.action
        out = {
            "sandbox_id": sandbox.sandbox_id,
            "generation": body.generation,
            "outcome": decision.outcome,
            "action": action_view(a),
        }
        if a.state in ("Approved", "Applied", "DomainConflict"):
            if decision.outcome == "approved":
                coordinator.wake(sandbox)
            return JSONResponse(out, status_code=200, headers=NO_STORE)
        # The recorded decision is a refusal at approval time: the line couldn't be reserved.
        return JSONResponse({**out, "error": "rejected", "reason": a.reason}, status_code=409, headers=NO_STORE)

    @app.post(f"{API}/actions/{{action_id}}/reject")
    async def reject(action_id: str, body: RejectBody, _: Origin, sandbox: Current) -> JSONResponse:
        path = await decidable(sandbox, body.generation)
        try:
            decision = await with_ledger(
                path, lambda led: led.reject(action_id, generation=body.generation, now=ledger.utc_now())
            )
        except ledger.NotFound as exc:
            raise ApiError(404, "not_found", str(exc)) from exc
        except ledger.ConflictingDecision as exc:
            raise ApiError(409, "conflicting_decision", str(exc)) from exc
        except ledger.StaleGeneration as exc:
            raise ApiError(409, "stale_generation", str(exc)) from exc
        except (ledger.GenerationClosed, ledger.DeadlinePassed) as exc:
            raise ApiError(410, exc.code, str(exc)) from exc
        out = {
            "sandbox_id": sandbox.sandbox_id,
            "generation": body.generation,
            "outcome": decision.outcome,
            "action": action_view(decision.action),
        }
        return JSONResponse(out, status_code=200, headers=NO_STORE)

    # ---- ledger and receipts ------------------------------------------------------------------------------------

    @app.get(f"{API}/ledger")
    async def get_ledger(
        sandbox: Current,
        after: Annotated[int, Query(ge=0, le=INT64_MAX)] = 0,
        generation: Annotated[int | None, Query(ge=1, le=INT64_MAX)] = None,
    ) -> dict[str, Any]:
        g = chosen(sandbox, generation)
        path = await coordinator.materialized(sandbox.sandbox_id, g)
        if path is None:
            return {
                "sandbox_id": sandbox.sandbox_id,
                "generation": g,
                "entries": [],
                "totals": None,
                "next_after": None,
            }

        def read(led: ledger.Ledger) -> tuple[list[dict[str, Any]], dict[str, Any]]:
            return led.entries(after=after), led.totals()

        entries, totals = await with_ledger(path, read)
        nxt = entries[-1]["entry_no"] if len(entries) == config.READ_PAGE_LIMIT.value else None
        return {
            "sandbox_id": sandbox.sandbox_id,
            "generation": g,
            "entries": entries,
            "totals": totals,
            "next_after": nxt,
        }

    @app.get(f"{API}/receipts")
    async def get_receipts(
        sandbox: Current,
        cursor: str | None = None,
        generation: Annotated[int | None, Query(ge=1, le=INT64_MAX)] = None,
    ) -> dict[str, Any]:
        g = chosen(sandbox, generation)
        path = await coordinator.materialized(sandbox.sandbox_id, g)
        if path is None:
            return {"sandbox_id": sandbox.sandbox_id, "generation": g, "receipts": [], "next_cursor": None}
        rows = await with_ledger(path, lambda led: led.receipts(after=cursor))
        nxt = rows[-1]["action_id"] if len(rows) == config.READ_PAGE_LIMIT.value else None
        return {"sandbox_id": sandbox.sandbox_id, "generation": g, "receipts": rows, "next_cursor": nxt}

    # ---- the crash demo -----------------------------------------------------------------------------------------

    def controls() -> dict[str, Any]:
        if settings.pidfd_available:
            return {"available": True}
        return {
            "available": False,
            "reason": "pidfd_unavailable",
            "detail": "worker kill and restart need Linux pidfd; this run is on another system",
        }

    def lease_body(lease: Any, child: Any) -> dict[str, Any]:
        return {
            "lease": {"state": lease.state, "deadline": lease.deadline, "generation": lease.generation},
            "worker": None
            if child is None
            else {"pid": child.pid, "start_ticks": child.start_ticks, "instance": child.instance_id},
        }

    @app.post(f"{API}/demo-lease")
    async def demo_lease(request: Request, _: Origin, sandbox: Current, address: Address) -> JSONResponse:
        if not settings.pidfd_available:
            raise ApiError(503, "worker_control_unavailable", controls()["detail"])
        source = authority.network_keys(address)
        nonce, _sep, solution = (request.headers.get("x-field-proof") or "").partition(":")
        spent: list[Challenge] = []

        def prove() -> bool:
            # Called by the coordinator only when a new lease needs a proof: a replay or a lease below the
            # watermark never spends one.
            challenge = challenges.take(nonce or None, solution or None)
            if challenge is not None:
                spent.append(challenge)
            return challenge is not None

        try:
            # Admission, a queued request's replay, the budgets, the slots and the proof-of-work watermark are all
            # decided by the coordinator under one lock. Occupancy counts held and queued leases, not processes.
            lease, child = await coordinator.start_demo(
                sandbox, source=source, proof_watermark=config.POW_WATERMARK.value, prove=prove
            )
        except ProofRequired:
            c = challenges.issue()
            raise ApiError(
                401,
                "proof_of_work_required",
                "solve the challenge and retry",
                challenge={"nonce": c.nonce, "bits": c.bits},
            ) from None
        except Exception as exc:
            for challenge in spent:
                challenges.give_back(challenge)  # refused for another reason: the visitor's work isn't lost
            if isinstance(exc, LeaseRefused):
                budget = exc.reason in ("address_lease_budget", "prefix_lease_budget", "queue_full")
                raise ApiError(429 if budget else 409, exc.reason) from exc
            if isinstance(exc, AdmissionRefused):
                raise refusal(exc) from exc
            if isinstance(exc, PidfdUnavailable):
                raise ApiError(503, "worker_control_unavailable", str(exc)) from exc
            if isinstance(exc, SupervisorError):
                raise ApiError(503, "busy_retry", "the worker couldn't be started; retry", retryable=True) from exc
            raise
        return JSONResponse(lease_body(lease, child), status_code=200 if child is not None else 202, headers=NO_STORE)

    @app.get(f"{API}/worker")
    async def get_worker(sandbox: Current) -> dict[str, Any]:
        lease = coordinator.lease(sandbox.sandbox_id)
        g = sandbox.active_generation
        live = coordinator.supervisor.live(sandbox.sandbox_id, g, "demo")
        path = await coordinator.materialized(sandbox.sandbox_id, g)
        last = None
        if path is not None:

            def read(led: ledger.Ledger) -> Any:
                with db.read(led.conn):
                    row = led.conn.execute(
                        "SELECT pid, start_ticks, worker_instance_id, exit_signal, exit_code, exited_at FROM worker_run"
                        " WHERE exited_at IS NOT NULL AND worker_instance_id LIKE 'w-%'"
                        " ORDER BY worker_run_id DESC LIMIT 1"
                    ).fetchone()
                return None if row is None else dict(row)

            last = await with_ledger(path, read)
        return {
            "sandbox_id": sandbox.sandbox_id,
            "generation": g,
            "lease": None if lease is None else {"state": lease.state, "deadline": lease.deadline},
            "worker": None
            if live is None
            else {
                "pid": live.pid,
                "start_ticks": live.start_ticks,
                "instance": live.instance_id,
                "started_at": live.started_at,
            },
            "last_exit": last,
            "controls": controls(),
        }

    @app.post(f"{API}/worker/kill")
    async def kill(_: Origin, sandbox: Current) -> JSONResponse:
        if not settings.pidfd_available:
            raise ApiError(503, "worker_control_unavailable", controls()["detail"], demo="incomplete")
        try:
            exit_ = await coordinator.kill(sandbox)
        except (LeaseRefused, AdmissionRefused) as exc:
            raise ApiError(409, exc.reason, demo="incomplete") from exc
        except NoLiveWorker as exc:
            raise ApiError(409, "no_live_worker", str(exc), demo="incomplete") from exc
        except ExitNotObserved as exc:
            raise ApiError(503, "exit_not_observed", str(exc), demo="incomplete") from exc
        return JSONResponse({"exit": asdict(exit_)}, status_code=202, headers=NO_STORE)

    @app.post(f"{API}/worker/restart")
    async def restart(_: Origin, sandbox: Current) -> JSONResponse:
        if not settings.pidfd_available:
            raise ApiError(503, "worker_control_unavailable", controls()["detail"], demo="incomplete")
        try:
            child = await coordinator.restart(sandbox)
        except LeaseRefused as exc:
            status = {"restart_budget": 429, "stopping": 503}.get(exc.reason, 409)
            raise ApiError(status, exc.reason, demo="incomplete") from exc
        except AdmissionRefused as exc:
            raise ApiError(409, exc.reason, demo="incomplete") from exc
        except SlotsFull as exc:
            raise ApiError(
                503, "no_worker_slot", "no worker slot is free; approvals stay held", retryable=True
            ) from exc
        worker = {"pid": child.pid, "start_ticks": child.start_ticks, "instance": child.instance_id}
        return JSONResponse({"worker": worker}, status_code=202, headers=NO_STORE)

    # ---- events (SSE) ------------------------------------------------------------------------------------------

    def resume_point(header: str | None, active: int, after: int) -> tuple[int, int]:
        """Where a stream starts: after ``Last-Event-ID`` ("<generation>:<seq>") when it names a generation up to
        the active one, otherwise after ``?after=`` in the active generation. Odd ids are ignored, never errors."""
        last_g, sep, last_seq = (header or "").partition(":")
        ok = sep and all(0 < len(x) <= 18 and x.isdigit() and x.isascii() for x in (last_g, last_seq))
        if ok and 1 <= int(last_g) <= active:
            return int(last_g), int(last_seq)
        return active, after

    @app.get(f"{API}/events")
    async def events(
        request: Request,
        session: Session,
        sandbox: Current,
        after: Annotated[int, Query(ge=0, le=INT64_MAX)] = 0,
    ) -> StreamingResponse:
        g, cursor = resume_point(request.headers.get("last-event-id"), sandbox.active_generation, after)
        if (
            streams.total >= config.SSE_TOTAL.value
            or streams.by_session.get(session, 0) >= config.SSE_PER_SESSION.value
        ):
            raise ApiError(429, "too_many_streams")
        streams.total += 1
        streams.by_session[session] = streams.by_session.get(session, 0) + 1
        released = False

        def release() -> None:
            nonlocal released
            if released:
                return
            released = True
            streams.total -= 1
            streams.by_session[session] -= 1
            if streams.by_session[session] <= 0:
                del streams.by_session[session]

        def events_after(seq: int) -> Callable[[ledger.Ledger], list[dict[str, Any]]]:
            return lambda led: led.events(after=seq)

        async def gen(g: int, cursor: int) -> AsyncIterator[bytes]:
            beat = time.monotonic()
            while not await request.is_disconnected():
                if stopping.requested:
                    yield b'event: end\ndata: {"reason":"server_stopping"}\n\n'
                    return
                now_sb = coordinator.sandbox(sandbox.sandbox_id)
                if now_sb is None or authority.validate(request.cookies.get(COOKIE), now_ms()) is None:
                    yield b"event: end\ndata: {}\n\n"
                    return
                if now_sb.active_generation != g:
                    g, cursor = now_sb.active_generation, 0
                    yield f"event: generation\ndata: {json.dumps({'generation': g})}\n\n".encode()
                path = await coordinator.materialized(sandbox.sandbox_id, g)
                # Each push comes from a fresh, bounded read that has ended before we yield.
                rows = await with_ledger(path, events_after(cursor)) if path is not None else []
                for row in rows:
                    cursor = row["seq"]
                    data = json.dumps({**row, "generation": g}, separators=(",", ":"))
                    yield f"id: {g}:{row['seq']}\nevent: {row['kind']}\ndata: {data}\n\n".encode()
                if not rows:
                    if time.monotonic() - beat > 15:
                        beat = time.monotonic()
                        yield b": keepalive\n\n"
                    await asyncio.sleep(config.SSE_POLL.value / 1000)

        try:
            headers = {**NO_STORE, "X-Accel-Buffering": "no"}
            return _Stream(gen(g, cursor), release, media_type="text/event-stream", headers=headers)
        except BaseException:
            release()
            raise

    # ---- configuration and health --------------------------------------------------------------------------

    @app.get(f"{API}/config")
    async def get_config() -> dict[str, Any]:
        return {
            "policy_version": config.POLICY_VERSION,
            "threshold_cents": config.THRESHOLD_CENTS,
            "currency": config.CURRENCY,
            "read_only": True,
            "tunables": [asdict(t) for t in config.ALL],
        }

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        status, body = await health.report()  # coordinator reads stay on the loop's thread, which owns them
        return JSONResponse(body, status_code=status, headers=NO_STORE)

    # ---- static files for local runs only (nginx serves them in production) ----------------------------------

    if settings.web_dir is not None:
        web = settings.web_dir.resolve()

        @app.get(f"{PREFIX}/{{path:path}}")
        async def static(path: str) -> Response:
            if path.startswith("api/"):
                raise ApiError(404, "not_found")
            target = (web / (path or "index.html")).resolve()
            if web not in target.parents and target != web:
                raise ApiError(404, "not_found")
            if target.is_dir():
                target = target / "index.html"
            if not target.is_file():
                raise ApiError(404, "not_found")
            return FileResponse(target)

    app.add_middleware(BodyLimit, limit=config.BODY_LIMIT.value)
    return app
