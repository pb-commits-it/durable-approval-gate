"""A small proof of work for new demo leases above an occupancy watermark (architecture §3, ADR 002).

It is a cost control, never authentication. The challenge is ``sha256(nonce + ":" + solution)`` with at least
``bits`` leading zero bits. Nonces are single-use, expire, and are held in memory only (bounded).
"""

from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import dataclass

MAX_OUTSTANDING = 4_096
NONCE_LIFETIME_S = 120


@dataclass(frozen=True)
class Challenge:
    nonce: str
    bits: int
    expires_at: float


def leading_zero_bits(digest: bytes) -> int:
    count = 0
    for byte in digest:
        if byte == 0:
            count += 8
            continue
        count += 8 - byte.bit_length()
        break
    return count


def solves(nonce: str, solution: str, bits: int) -> bool:
    if not solution or len(solution) > 64:
        return False
    return leading_zero_bits(hashlib.sha256(f"{nonce}:{solution}".encode()).digest()) >= bits


class Challenges:
    def __init__(self, bits: int) -> None:
        self.bits = bits
        self._open: dict[str, Challenge] = {}

    def issue(self) -> Challenge:
        now = time.monotonic()
        self._open = {k: c for k, c in self._open.items() if c.expires_at > now}
        if len(self._open) >= MAX_OUTSTANDING:
            oldest = min(self._open.values(), key=lambda c: c.expires_at)
            del self._open[oldest.nonce]
        challenge = Challenge(secrets.token_hex(16), self.bits, now + NONCE_LIFETIME_S)
        self._open[challenge.nonce] = challenge
        return challenge

    def redeem(self, nonce: str | None, solution: str | None) -> bool:
        """True once for a live nonce with a valid solution; the nonce is spent either way."""
        if not nonce or solution is None:
            return False
        challenge = self._open.pop(nonce, None)
        if challenge is None or challenge.expires_at <= time.monotonic():
            return False
        return solves(nonce, solution, challenge.bits)
