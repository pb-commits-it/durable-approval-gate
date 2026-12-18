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

SESSION_LIFETIME = Tunable(
    "session_lifetime",
    3_600,
    "s",
    "a visitor cookie granting access indefinitely; it is not renewed by use",
)
MINT_PER_ADDRESS = Tunable(
    "mint_per_address",
    10,
    "sessions per window",
    "one address minting sessions to reset its budgets by dropping cookies",
)
MINT_PER_PREFIX = Tunable(
    "mint_per_prefix",
    40,
    "sessions per window",
    "one network (IPv4 /24, IPv6 /56) filling the session registry",
)
MINT_AGGREGATE = Tunable(
    "mint_aggregate",
    400,
    "sessions per window",
    "the registry and its disk growing faster than the sweep removes expired sessions",
)
MINT_WINDOW = Tunable("mint_window", 3_600, "s", "budget counters that never reset or reset too often")
BODY_LIMIT = Tunable(
    "body_limit",
    2_048,
    "bytes",
    "large request bodies tying up memory on the shared host; larger bodies get 413 before parsing",
)
SSE_POLL = Tunable(
    "sse_poll",
    500,
    "ms",
    "an event stream reading the database in a tight loop; each push is a fresh bounded read",
)
SSE_PER_SESSION = Tunable(
    "sse_per_session",
    2,
    "streams",
    "one visitor holding many open event streams",
)
SSE_TOTAL = Tunable("sse_total", 200, "streams", "open event streams exhausting descriptors or memory")
POW_WATERMARK = Tunable(
    "pow_watermark",
    50,
    "percent of demo slots in use",
    "demo slots being taken by automated requests; above this, a demo lease needs a small proof of work",
)
POW_BITS = Tunable(
    "pow_bits",
    18,
    "leading zero bits",
    "a challenge so cheap it deters nothing, or so costly it locks out slow phones",
)
DISK_HIGH_WATER = Tunable(
    "disk_high_water",
    512,
    "MiB free",
    "the state disk filling up; below this, new sandboxes are refused globally (503)",
)

WORKER_MEMORY_MAX = Tunable(
    "worker_memory_max",
    128,
    "MiB per worker cgroup leaf",
    "one worker's memory growth reaching the coordinator or sibling services",
)
WORKER_TASKS_MAX = Tunable("worker_tasks_max", 16, "tasks per worker", "a worker forking without bound")
WORKER_OOM_SCORE_ADJ = Tunable(
    "worker_oom_score_adj",
    500,
    "oom_score_adj",
    "an OOM kill landing on the coordinator instead of a worker",
)
LEASES_PER_ADDRESS = Tunable(
    "leases_per_address",
    1,
    "active or queued demo leases",
    "one address taking every crash-demo slot by rotating cookies",
)
LEASES_PER_PREFIX = Tunable(
    "leases_per_prefix",
    2,
    "active or queued demo leases",
    "one network (IPv4 /24, IPv6 /56) taking every crash-demo slot",
)
LEASE_QUEUE_MAX = Tunable("lease_queue_max", 8, "queued leases", "a lease queue that grows without bound")
ACTIONS_PER_GENERATION = Tunable(
    "actions_per_generation",
    200,
    "proposals",
    "one visitor growing a generation file without bound",
)
GENERATIONS_PER_SANDBOX = Tunable(
    "generations_per_sandbox",
    20,
    "generations",
    "one visitor creating generation files without bound by resetting in a loop",
)
RESTARTS_PER_LEASE = Tunable(
    "restarts_per_lease",
    30,
    "worker starts",
    "one lease churning worker processes without bound",
)
SHUTDOWN_GRACE = Tunable(
    "shutdown_grace",
    5,
    "s",
    "a stop or restart of the service waiting forever on open event streams",
)
SANDBOXES_LIVE = Tunable(
    "sandboxes_live",
    200,
    "sandboxes not yet inactive",
    "visitor databases accumulating faster than closures retire them; past this, new sandboxes get 429",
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
    SESSION_LIFETIME,
    MINT_PER_ADDRESS,
    MINT_PER_PREFIX,
    MINT_AGGREGATE,
    MINT_WINDOW,
    BODY_LIMIT,
    SSE_POLL,
    SSE_PER_SESSION,
    SSE_TOTAL,
    POW_WATERMARK,
    POW_BITS,
    DISK_HIGH_WATER,
    WORKER_MEMORY_MAX,
    WORKER_TASKS_MAX,
    WORKER_OOM_SCORE_ADJ,
    LEASES_PER_ADDRESS,
    LEASES_PER_PREFIX,
    LEASE_QUEUE_MAX,
    ACTIONS_PER_GENERATION,
    GENERATIONS_PER_SANDBOX,
    RESTARTS_PER_LEASE,
    SHUTDOWN_GRACE,
    SANDBOXES_LIVE,
)
