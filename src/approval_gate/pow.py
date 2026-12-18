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

    def take(self, nonce: str | None, solution: str | None) -> Challenge | None:
        """Spend a live nonce. Its challenge comes back only if the solution is valid; the nonce is spent
        either way, so one solution can't be used twice, even by two requests at once."""
        if not nonce or solution is None:
            return None
        challenge = self._open.pop(nonce, None)
        if challenge is None or challenge.expires_at <= time.monotonic():
            return None
        return challenge if solves(nonce, solution, challenge.bits) else None

    def give_back(self, challenge: Challenge) -> None:
        """Make a solved challenge usable again when its request was refused for another reason."""
        if challenge.expires_at > time.monotonic() and len(self._open) < MAX_OUTSTANDING:
            self._open[challenge.nonce] = challenge

    def redeem(self, nonce: str | None, solution: str | None) -> bool:
        """True once for a live nonce with a valid solution; the nonce is spent either way."""
        return self.take(nonce, solution) is not None
