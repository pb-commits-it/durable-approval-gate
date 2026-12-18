"""API v1 contract fixtures: the real app, session authority and coordinator; workers are the in-process stand-in."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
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
    others: list[httpx.AsyncClient] = field(default_factory=list)

    def visitor(self, address: str | None = None) -> Stack:
        """Another visitor on the same service, with its own cookies; ``address`` is what nginx forwards."""
        headers = {} if address is None else {"X-Forwarded-For": address}
        client = httpx.AsyncClient(transport=self.client._transport, base_url="https://test.example", headers=headers)
        self.others.append(client)
        return Stack(client, self.coordinator, self.authority, self.supervisor, self.others)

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

    async def make(
        *,
        pidfd: bool = True,
        demo_slots: int = 4,
        forwarded: bool = False,
        address: str = "",
        name: str = "a",
        spawn_delay_s: float = 0.0,
    ) -> Stack:
        sup = InProcessSupervisor(demo_slots=demo_slots, spawn_delay_s=spawn_delay_s)
        coord = Coordinator(tmp_path / name, supervisor=sup, workers_available=pidfd)  # as serve.py wires it
        sup.on_exit = coord.on_worker_exit
        coord.open()
        auth = session.build(tmp_path / name, origin=ORIGIN, secure_cookie=True)
        app = create_app(
            Settings(origin=ORIGIN, trust_forwarded_address=forwarded, pidfd_available=pidfd),
            coord,
            auth,
            Health(coord, tmp_path / name, authority=auth),
        )
        headers = {"X-Forwarded-For": address} if address else {}
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test.example", headers=headers
        )
        s = Stack(client, coord, auth, sup)
        made.append(s)
        return s

    yield make
    for s in made:
        for other in s.others:
            await other.aclose()
        await s.client.aclose()
        await s.coordinator.stop()
        s.authority.close()


@pytest.fixture
async def stack(make_stack: Callable[..., object]) -> Stack:
    s = await make_stack()  # type: ignore[misc]
    assert isinstance(s, Stack)
    return s
