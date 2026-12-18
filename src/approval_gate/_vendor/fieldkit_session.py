"""session/v1: the single visitor-session authority for the field host (platform ADR 006, note N-01).

- The ``field_visitor`` token is 32 random bytes (base64url). Only its SHA-256 is stored.
- The cookie is ``Path=/; Secure; HttpOnly; SameSite=Strict`` with no ``Domain`` and a server-side expiry.
  Validation never extends it: there is no sliding renewal.
- Only :meth:`SessionAuthority.mint` creates a session. It checks the exact ``Origin`` and the issuance
  budgets (per address, per network prefix, and aggregate) before it allocates anything. A request with a
  valid cookie reuses it and spends no budget. :meth:`SessionAuthority.validate` never creates anything.
- The registry is its own SQLite file (``session/v1/registry.db``): ``STRICT`` tables, WAL, explicit
  ``BEGIN IMMEDIATE`` transactions. It sits apart from every service's ledger, so a ledger's schema-major
  drain never blocks session validation.
- It stores no visitor free text. Budget counters are keyed by an HMAC of the network identity under a
  random key kept in the registry; raw addresses are never written.

Every limit (lifetime, budgets, window, prefix lengths) is a parameter. The defaults a service uses are its
own, and are to be measured.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import secrets
import sqlite3
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1
COOKIE = "field_visitor"

SCHEMA = (
    "CREATE TABLE meta (id INTEGER PRIMARY KEY CHECK (id = 1),"
    " schema_version INTEGER NOT NULL CHECK (schema_version = 1),"
    " network_key BLOB NOT NULL CHECK (length(network_key) = 32)) STRICT",
    "CREATE TABLE session (session_hash TEXT PRIMARY KEY CHECK (length(session_hash) = 64),"
    " created_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL CHECK (expires_ms > created_ms)) STRICT",
    "CREATE INDEX session_by_expiry ON session (expires_ms)",
    "CREATE TABLE issuance (scope TEXT NOT NULL CHECK (scope IN ('address', 'prefix', 'aggregate')),"
    " key TEXT NOT NULL, window_start_ms INTEGER NOT NULL, count INTEGER NOT NULL CHECK (count >= 0),"
    " PRIMARY KEY (scope, key, window_start_ms)) STRICT",
)


class Refused(Exception):
    """A mint request was refused before anything was allocated. ``status`` is the HTTP status to send."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


class RegistryBusy(RuntimeError):
    """The registry's write lock wasn't obtained in time. Nothing was issued; the caller may retry."""


@dataclass(frozen=True)
class Budget:
    """Sessions that may be issued per window, by scope. Zero refuses every request of that scope."""

    per_address: int
    per_prefix: int
    aggregate: int
    window_s: int

    def __post_init__(self) -> None:
        if min(self.per_address, self.per_prefix, self.aggregate) < 0 or self.window_s <= 0:
            raise ValueError("budgets must be non-negative and the window positive")


@dataclass(frozen=True)
class Minted:
    session_hash: str
    expires_ms: int
    token: str | None
    """The new token to set as the cookie; ``None`` when an existing valid session was reused."""

    @property
    def created(self) -> bool:
        return self.token is not None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii", "strict")).hexdigest()


def network_identity(address: str, *, ipv4_prefix: int, ipv6_prefix: int) -> tuple[str, str]:
    """Return ``(address, prefix)`` as canonical strings. IPv4-mapped IPv6 counts as IPv4."""
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError as exc:
        raise Refused(400, "unusable_network_identity") from exc
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    bits = ipv4_prefix if ip.version == 4 else ipv6_prefix
    network = ipaddress.ip_network(f"{ip}/{bits}", strict=False)
    return str(ip), str(network)


class SessionAuthority:
    def __init__(
        self,
        path: Path,
        *,
        origin: str,
        lifetime_s: int,
        budget: Budget,
        busy_timeout_ms: int = 2_000,
        ipv4_prefix: int = 24,
        ipv6_prefix: int = 56,
        secure_cookie: bool = True,
    ) -> None:
        if not origin or origin.endswith("/"):
            raise ValueError("origin must be an exact scheme://host[:port] with no trailing slash")
        if lifetime_s <= 0:
            raise ValueError("lifetime must be positive")
        if not (0 <= ipv4_prefix <= 32 and 0 <= ipv6_prefix <= 128):
            raise ValueError("prefix lengths must be 0-32 for IPv4 and 0-128 for IPv6")
        if busy_timeout_ms < 0:
            raise ValueError("busy timeout must not be negative")
        self.path = path
        self.origin = origin
        self.lifetime_ms = lifetime_s * 1000
        self.budget = budget
        self.busy_timeout_ms = busy_timeout_ms
        self.ipv4_prefix = ipv4_prefix
        self.ipv6_prefix = ipv6_prefix
        self.secure_cookie = secure_cookie
        self._conn: sqlite3.Connection | None = None
        self._key = b""
        self._lock = threading.RLock()  # one connection, used from any thread one call at a time

    # ---- storage -----------------------------------------------------------------------------

    def open(self) -> None:
        """Open the registry, creating it on first use. If any step fails, its connection is closed and the
        authority stays closed: no connection and no key, so nothing can be read or keyed through it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            f"file:{urllib.parse.quote(str(self.path))}?mode=rwc",
            uri=True,
            isolation_level=None,
            timeout=self.busy_timeout_ms / 1000,
            check_same_thread=False,
        )
        try:
            conn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA foreign_keys = ON")
            self._check_pragmas(conn)
            key = self._network_key(conn)
        except BaseException:
            conn.close()
            raise
        with self._lock:
            self._conn, self._key = conn, key

    @staticmethod
    def _network_key(conn: sqlite3.Connection) -> bytes:
        """Create the schema and key on first use, check the schema version, and return the key."""
        try:
            conn.execute("BEGIN IMMEDIATE")
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
            ).fetchone()
            if not exists:
                for stmt in SCHEMA:
                    conn.execute(stmt)
                conn.execute(
                    "INSERT INTO meta (id, schema_version, network_key) VALUES (1, ?, ?)",
                    (SCHEMA_VERSION, secrets.token_bytes(32)),
                )
            row = conn.execute(
                "SELECT schema_version, network_key FROM meta WHERE id = 1"
            ).fetchone()
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        if row is None or row[0] != SCHEMA_VERSION:
            raise RuntimeError("session registry has an unexpected schema version")
        return bytes(row[1])

    def close(self) -> None:
        with self._lock:  # never under a call in progress on another thread
            if self._conn is not None:
                self._conn.close()
            self._conn = None
            self._key = b""

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("session registry is not open")
        return self._conn

    def _check_pragmas(self, conn: sqlite3.Connection) -> None:
        got = (
            conn.execute("PRAGMA journal_mode").fetchone()[0],
            conn.execute("PRAGMA synchronous").fetchone()[0],
            conn.execute("PRAGMA foreign_keys").fetchone()[0],
            conn.execute("PRAGMA busy_timeout").fetchone()[0],
        )
        if got != ("wal", 2, 1, int(self.busy_timeout_ms)):
            raise RuntimeError(f"session registry settings differ from the contract: {got}")

    def _begin(self) -> None:
        self._check_pragmas(self.conn)
        try:
            self.conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) or 0
            if code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or "locked" in str(exc):
                raise RegistryBusy("session registry is busy") from exc
            raise

    # ---- cookies -----------------------------------------------------------------------------

    def cookie(self, token: str) -> str:
        """The ``Set-Cookie`` value for a newly minted token."""
        secure = "; Secure" if self.secure_cookie else ""
        max_age = self.lifetime_ms // 1000
        return f"{COOKIE}={token}; Path=/{secure}; HttpOnly; SameSite=Strict; Max-Age={max_age}"

    # ---- validation (never creates anything) ------------------------------------------------

    def validate(self, token: str | None, now_ms: int) -> str | None:
        """Return the session hash for a valid, unexpired token; otherwise ``None``. Writes nothing."""
        if not token or len(token) > 128 or not token.isascii():
            return None
        digest = token_hash(token)
        with self._lock:
            rows = self.conn.execute(
                "SELECT expires_ms FROM session WHERE session_hash = ?", (digest,)
            ).fetchall()
        if not rows or rows[0][0] <= now_ms:
            return None
        return digest

    def session(self, token: str | None, now_ms: int) -> tuple[str, int] | None:
        """``(session_hash, expires_ms)`` for a valid, unexpired token, read in one query; otherwise ``None``."""
        if not token or len(token) > 128 or not token.isascii():
            return None
        digest = token_hash(token)
        with self._lock:
            rows = self.conn.execute(
                "SELECT expires_ms FROM session WHERE session_hash = ?", (digest,)
            ).fetchall()
        if not rows or rows[0][0] <= now_ms:
            return None
        return digest, int(rows[0][0])

    def expires_ms(self, session_hash: str) -> int | None:
        """The server-side expiry of a session, for the metadata nginx forwards to a destination service."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT expires_ms FROM session WHERE session_hash = ?", (session_hash,)
            ).fetchall()
        return int(rows[0][0]) if rows else None

    # ---- minting -----------------------------------------------------------------------------

    def _key_for(self, value: str) -> str:
        key = self._key  # read once: close() clears it, and an empty key would be no key at all
        if len(key) != 32:
            raise RuntimeError("session registry is not open")
        return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()

    def network_keys(self, address: str) -> tuple[str, str]:
        """Keyed hashes of an address and its prefix, for a service's own per-source budgets.

        The same keys the issuance budgets use; the raw address never needs to be stored anywhere.
        """
        addr, prefix = network_identity(
            address, ipv4_prefix=self.ipv4_prefix, ipv6_prefix=self.ipv6_prefix
        )
        return self._key_for(addr), self._key_for(prefix)

    def mint(
        self, *, origin: str | None, address: str, presented: str | None, now_ms: int
    ) -> Minted:
        """Issue a session after the exact-Origin check and the budgets, or reuse a valid one.

        Raises :class:`Refused` (403 bad origin, 400 unusable address, 429 budget) before allocating
        anything, and :class:`RegistryBusy` when the registry is locked.
        """
        if origin != self.origin:
            raise Refused(403, "origin_not_allowed")
        addr, prefix = network_identity(
            address, ipv4_prefix=self.ipv4_prefix, ipv6_prefix=self.ipv6_prefix
        )
        window_ms = self.budget.window_s * 1000
        window = now_ms - now_ms % window_ms
        scopes = (
            ("address", self._key_for(addr), self.budget.per_address),
            ("prefix", self._key_for(prefix), self.budget.per_prefix),
            ("aggregate", "all", self.budget.aggregate),
        )
        with self._lock:
            return self._mint(scopes, window, presented, now_ms)

    def _mint(
        self,
        scopes: tuple[tuple[str, str, int], ...],
        window: int,
        presented: str | None,
        now_ms: int,
    ) -> Minted:
        self._begin()
        try:
            existing = self.validate(presented, now_ms)
            if existing is not None:
                expires = self.conn.execute(
                    "SELECT expires_ms FROM session WHERE session_hash = ?", (existing,)
                ).fetchone()[0]
                self.conn.execute("COMMIT")
                return Minted(existing, int(expires), None)
            for scope, key, limit in scopes:
                row = self.conn.execute(
                    "SELECT count FROM issuance WHERE scope = ? AND key = ? AND window_start_ms = ?",
                    (scope, key, window),
                ).fetchone()
                if (row[0] if row else 0) >= limit:
                    raise Refused(429, f"{scope}_budget_spent")
            token = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
            digest = token_hash(token)
            expires_ms = now_ms + self.lifetime_ms
            self.conn.execute(
                "INSERT INTO session (session_hash, created_ms, expires_ms) VALUES (?, ?, ?)",
                (digest, now_ms, expires_ms),
            )
            for scope, key, _ in scopes:
                self.conn.execute(
                    "INSERT INTO issuance (scope, key, window_start_ms, count) VALUES (?, ?, ?, 1)"
                    " ON CONFLICT (scope, key, window_start_ms) DO UPDATE SET count = count + 1",
                    (scope, key, window),
                )
            self.conn.execute("COMMIT")
            return Minted(digest, expires_ms, token)
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    # ---- upkeep ------------------------------------------------------------------------------

    def sweep(self, now_ms: int) -> int:
        """Delete expired sessions and finished budget windows. Returns the sessions removed."""
        window_ms = self.budget.window_s * 1000
        with self._lock:
            return self._sweep(now_ms, window_ms)

    def _sweep(self, now_ms: int, window_ms: int) -> int:
        self._begin()
        try:
            gone = self.conn.execute(
                "DELETE FROM session WHERE expires_ms <= ?", (now_ms,)
            ).rowcount
            self.conn.execute(
                "DELETE FROM issuance WHERE window_start_ms < ?", (now_ms - now_ms % window_ms,)
            )
            self.conn.execute("COMMIT")
            return int(gone)
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def active(self, now_ms: int) -> int:
        with self._lock:
            rows = self.conn.execute(
                "SELECT COUNT(*) FROM session WHERE expires_ms > ?", (now_ms,)
            ).fetchall()
        return int(rows[0][0])
