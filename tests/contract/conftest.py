"""API v1 contract fixtures: the real app, session authority and coordinator; workers are the in-process stand-in."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

from approval_gate import session
from approval_gate.app import API, Settings, create_app
from approval_gate.coordinator import Coordinator
from approval_gate.health import Health
from approval_gate.session import SessionAuthority
from tests.fakes import InProcessSupervisor

ORIGIN = "http://test.example"


@dataclass
class Stack:
    client: httpx.AsyncClient
    coordinator: Coordinator
    authority: SessionAuthority
    supervisor: InProcessSupervisor

    async def start(self) -> None:
        r = await self.client.post("/session/", headers={"Origin": ORIGIN})
        assert r.status_code == 201, r.text
        r = await self.client.post(f"{API}/sandbox", headers={"Origin": ORIGIN})
        assert r.status_code == 201, r.text

    async def post(self, path: str, json: object = None, **kw: object) -> httpx.Response:
        headers = {"Origin": ORIGIN, **kw.pop("headers", {})}  # type: ignore[dict-item]
        return await self.client.post(f"{API}{path}", json=json, headers=headers, **kw)  # type: ignore[arg-type]

    async def get(self, path: str, **kw: object) -> httpx.Response:
        return await self.client.get(f"{API}{path}", **kw)  # type: ignore[arg-type]


MakeStack = Callable[..., "AsyncIterator[Stack]"]


@pytest.fixture
async def make_stack(tmp_path: Path) -> AsyncIterator[Callable[..., object]]:
    made: list[Stack] = []

    async def make(*, pidfd: bool = True, demo_slots: int = 4, forwarded: bool = False, name: str = "a") -> Stack:
        sup = InProcessSupervisor(demo_slots=demo_slots)
        coord = Coordinator(tmp_path / name, supervisor=sup)
        sup.on_exit = coord.on_worker_exit
        coord.open()
        auth = session.build(tmp_path / name, origin=ORIGIN, secure_cookie=True)
        app = create_app(
            Settings(origin=ORIGIN, trust_forwarded_address=forwarded, pidfd_available=pidfd),
            coord,
            auth,
            Health(coord, tmp_path / name),
        )
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test.example")
        s = Stack(client, coord, auth, sup)
        made.append(s)
        return s

    yield make
    for s in made:
        await s.client.aclose()
        await s.coordinator.stop()
        s.authority.close()


@pytest.fixture
async def stack(make_stack: Callable[..., object]) -> Stack:
    s = await make_stack()  # type: ignore[misc]
    assert isinstance(s, Stack)
    return s
