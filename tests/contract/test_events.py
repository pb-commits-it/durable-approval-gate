"""The event stream over a real uvicorn server on a Unix socket: pushes arrive as they commit."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from approval_gate import session
from approval_gate.app import API, Settings, create_app
from approval_gate.coordinator import Coordinator
from approval_gate.health import Health
from tests.contract.conftest import ORIGIN
from tests.fakes import InProcessSupervisor


@pytest.fixture
async def served(tmp_path: Path) -> AsyncIterator[tuple[httpx.AsyncClient, FastAPI]]:
    sup = InProcessSupervisor()
    coord = Coordinator(tmp_path / "state", supervisor=sup)
    coord.open()
    auth = session.build(tmp_path / "state", origin=ORIGIN, secure_cookie=False)  # plain HTTP over the socket
    app = create_app(Settings(origin=ORIGIN, trust_forwarded_address=True), coord, auth, Health(coord, tmp_path))
    short = Path(tempfile.mkdtemp(prefix="p07-", dir="/tmp"))  # AF_UNIX paths are limited to about 104 bytes
    sock = short / "app.sock"
    srv = uvicorn.Server(uvicorn.Config(app, uds=str(sock), lifespan="off", log_level="warning"))
    task = asyncio.create_task(srv.serve())
    for _ in range(500):
        if srv.started or task.done():
            break
        await asyncio.sleep(0.01)
    if task.done():
        task.result()  # surfaces the startup error
    assert srv.started, "server did not start"
    client = httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(uds=str(sock)),
        base_url="http://test.example",
        headers={"X-Forwarded-For": "203.0.113.5"},  # what nginx sets from its peer address
    )
    try:
        yield client, app
    finally:
        await client.aclose()
        srv.should_exit = True
        await task
        await coord.stop()
        auth.close()
        shutil.rmtree(short, ignore_errors=True)


@pytest.fixture
def server(served: tuple[httpx.AsyncClient, FastAPI]) -> httpx.AsyncClient:
    return served[0]


async def read_events(lines: AsyncIterator[str], want: str, limit: int = 200) -> list[str]:
    seen: list[str] = []
    async for line in lines:
        if line.startswith("event: "):
            seen.append(line[len("event: ") :])
            if seen[-1] == want or len(seen) >= limit:
                return seen
    return seen


async def test_events_stream_and_new_commits_arrive(server: httpx.AsyncClient) -> None:
    await server.post("/session/", headers={"Origin": ORIGIN})
    await server.post(f"{API}/sandbox", headers={"Origin": ORIGIN})
    actions = (await server.get(f"{API}/actions", params={"state": "Waiting"})).json()["actions"]
    async with server.stream("GET", f"{API}/events", params={"after": 0}, timeout=10) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["cache-control"] == "no-store"
        lines = r.aiter_lines()
        first = await asyncio.wait_for(read_events(lines, "seed.line_returned_elsewhere"), 10)
        assert first[0] == "generation.created" and "action.proposed" in first
        a = actions[0]
        ok = await server.post(
            f"{API}/actions/{a['action_id']}/approve",
            json={"generation": 1, "payload_digest": a["payload_digest"]},
            headers={"Origin": ORIGIN},
        )
        assert ok.status_code == 200
        later = await asyncio.wait_for(read_events(lines, "action.approved"), 10)
        assert later[-1] == "action.approved"


async def test_stream_ids_carry_generation_and_sequence(server: httpx.AsyncClient) -> None:
    await server.post("/session/", headers={"Origin": ORIGIN})
    await server.post(f"{API}/sandbox", headers={"Origin": ORIGIN})
    async with server.stream("GET", f"{API}/events", params={"after": 3}, timeout=10) as r:
        lines = r.aiter_lines()
        async for line in lines:
            if line.startswith("id: "):
                assert line == "id: 1:4"
                break
        async for line in lines:
            if line.startswith("data: "):
                assert json.loads(line[6:])["seq"] == 4
                break


async def test_streams_per_session_are_bounded(server: httpx.AsyncClient) -> None:
    await server.post("/session/", headers={"Origin": ORIGIN})
    await server.post(f"{API}/sandbox", headers={"Origin": ORIGIN})
    async with (
        server.stream("GET", f"{API}/events", timeout=10) as one,
        server.stream("GET", f"{API}/events", timeout=10) as two,
    ):
        assert one.status_code == two.status_code == 200
        third = await server.get(f"{API}/events", timeout=10)
        assert third.status_code == 429 and third.json()["error"] == "too_many_streams"


async def test_a_reconnect_resumes_after_the_last_event_id(server: httpx.AsyncClient) -> None:
    await server.post("/session/", headers={"Origin": ORIGIN})
    await server.post(f"{API}/sandbox", headers={"Origin": ORIGIN})
    async with server.stream("GET", f"{API}/events", headers={"Last-Event-ID": "1:5"}, timeout=10) as r:
        async for line in r.aiter_lines():
            if line.startswith("id: "):
                assert line == "id: 1:6"  # what an EventSource sends back on reconnect, not ?after
                break


async def test_a_stop_ends_open_streams_and_frees_their_slots(served: tuple[httpx.AsyncClient, FastAPI]) -> None:
    server, app = served
    await server.post("/session/", headers={"Origin": ORIGIN})
    await server.post(f"{API}/sandbox", headers={"Origin": ORIGIN})
    async with server.stream("GET", f"{API}/events", timeout=10) as r:
        lines = r.aiter_lines()
        await asyncio.wait_for(read_events(lines, "generation.created"), 10)
        app.state.stopping.requested = True  # what the server's signal handler sets
        seen: list[str] = []

        async def rest() -> None:
            async for line in lines:
                seen.append(line)

        await asyncio.wait_for(rest(), 10)  # the stream ends by itself
        assert "event: end" in seen and 'data: {"reason":"server_stopping"}' in seen
    app.state.stopping.requested = False
    async with (
        server.stream("GET", f"{API}/events", timeout=10) as one,
        server.stream("GET", f"{API}/events", timeout=10) as two,
    ):
        assert one.status_code == two.status_code == 200  # the ended stream gave back its slot


async def test_an_odd_last_event_id_is_ignored_and_frees_its_slot(server: httpx.AsyncClient) -> None:
    await server.post("/session/", headers={"Origin": ORIGIN})
    await server.post(f"{API}/sandbox", headers={"Origin": ORIGIN})
    for odd in ("1:" + "9" * 4500, "1:" + "1" * 20, "x:y", "0:5", "99:1"):
        async with server.stream("GET", f"{API}/events", headers={"Last-Event-ID": odd}, timeout=10) as r:
            assert r.status_code == 200
            async for line in r.aiter_lines():
                if line.startswith("id: "):
                    assert line == "id: 1:1", odd  # from the start of the active generation
                    break
    async with (
        server.stream("GET", f"{API}/events", timeout=10) as one,
        server.stream("GET", f"{API}/events", timeout=10) as two,
    ):
        assert one.status_code == two.status_code == 200  # no slot was left behind
