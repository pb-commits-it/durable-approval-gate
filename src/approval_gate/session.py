"""Wiring for field-kit's session/v1 authority inside the coordinator (D1, D7; platform ADR 006).

The registry is ``<state>/session/v1/registry.db``, apart from the ledger's ``ledger/v1/`` namespace (N-01).
"""

from __future__ import annotations

import time
from pathlib import Path

from . import config
from ._vendor.fieldkit_session import COOKIE, Budget, Minted, Refused, RegistryBusy, SessionAuthority

__all__ = ["COOKIE", "Minted", "Refused", "RegistryBusy", "SessionAuthority", "build", "now_ms"]


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def build(state_dir: Path, *, origin: str, secure_cookie: bool = True) -> SessionAuthority:
    authority = SessionAuthority(
        state_dir / "session" / "v1" / "registry.db",
        origin=origin,
        lifetime_s=config.SESSION_LIFETIME.value,
        budget=Budget(
            per_address=config.MINT_PER_ADDRESS.value,
            per_prefix=config.MINT_PER_PREFIX.value,
            aggregate=config.MINT_AGGREGATE.value,
            window_s=config.MINT_WINDOW.value,
        ),
        busy_timeout_ms=config.BUSY_TIMEOUT.value,
        secure_cookie=secure_cookie,
    )
    authority.open()
    return authority
