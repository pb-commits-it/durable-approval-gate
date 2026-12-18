"""Fixed design values, and the operational values that are still to be measured (project ADR 0014).

Fixed design values come from the architecture and don't change with measurement: policy v1 and its $500.00
threshold. Everything else here is a conservative starting value, labelled ``to_be_measured``, with the real
failure it guards against. When a measurement exists, the value changes here together with its evidence.
"""

from __future__ import annotations

from dataclasses import dataclass

POLICY_VERSION = "v1"
THRESHOLD_CENTS = 50_000
CURRENCY = "USD"
SCHEMA_MAJOR = 1


@dataclass(frozen=True)
class Tunable:
    name: str
    value: int
    unit: str
    guards_against: str
    to_be_measured: bool = True


BUSY_TIMEOUT = Tunable(
    "busy_timeout",
    2_000,
    "ms",
    "a writer waiting forever behind another writer; past this the request gets a retryable 503",
)
READ_PAGE_LIMIT = Tunable(
    "read_page_limit",
    100,
    "rows",
    "one read holding a snapshot (and the WAL) open while it serialises a large result",
)
EVENT_DETAIL_BYTES = Tunable(
    "event_detail_bytes",
    2_048,
    "bytes",
    "event rows growing without bound; the schema's CHECK enforces the same limit",
    to_be_measured=False,
)

DEMO_SLOTS = Tunable(
    "demo_slots",
    4,
    "workers",
    "crash-demo workers using up the service's memory and task budget; above this, demo leases queue",
)
RECOVERY_SLOTS = Tunable(
    "recovery_slots",
    2,
    "workers",
    "drains starved by demo leases; recovery slots are reserved and demo leases can never take them",
)
EXIT_OBSERVE_TIMEOUT = Tunable(
    "exit_observe_timeout",
    5_000,
    "ms",
    "a kill whose exit is never observed being reported as done; past this the demo is reported incomplete",
)
WORKER_POLL = Tunable(
    "worker_poll",
    1_000,
    "ms",
    "a demo worker missing a wake-up (for example after a coordinator restart) and leaving an approval unsettled",
)
BREAKER_FAILURES = Tunable(
    "breaker_failures",
    3,
    "consecutive failed worker runs",
    "one sandbox's failing drain retrying forever and taking the recovery slot from other sandboxes",
)
DRAIN_BACKOFF = Tunable(
    "drain_backoff",
    500,
    "ms, doubled per consecutive failure",
    "a failing drain respawning in a tight loop",
)
CHECKPOINT_RETRY = Tunable(
    "checkpoint_retry",
    200,
    "ms",
    "a closure giving up on a busy WAL checkpoint instead of retrying after the reader closes",
)
LEASE_SECONDS = Tunable(
    "lease_seconds",
    600,
    "s",
    "one visitor holding a crash-demo worker indefinitely",
)
VISITOR_LIFETIME = Tunable(
    "visitor_lifetime",
    3_600,
    "s",
    "abandoned sandboxes accumulating; at the deadline the sandbox closes, drains and goes inactive",
)
RETENTION = Tunable(
    "receipt_retention",
    86_400,
    "s after settlement",
    "closed generations' files accumulating on disk; receipts stay readable until this has passed",
)

ALL: tuple[Tunable, ...] = (
    BUSY_TIMEOUT,
    READ_PAGE_LIMIT,
    EVENT_DETAIL_BYTES,
    DEMO_SLOTS,
    RECOVERY_SLOTS,
    EXIT_OBSERVE_TIMEOUT,
    WORKER_POLL,
    BREAKER_FAILURES,
    DRAIN_BACKOFF,
    CHECKPOINT_RETRY,
    LEASE_SECONDS,
    VISITOR_LIFETIME,
    RETENTION,
)
