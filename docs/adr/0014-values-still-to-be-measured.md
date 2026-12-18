# 0014 · Values still to be measured

Status: accepted for the build. The architecture resolved that "the first release ships conservative values taken from the platform's measurements"; those measurements don't exist yet.

## Decision

Every operational value the architecture marks "to be measured" lives in one module, `approval_gate.config`, as a named setting with:

- its conservative value;
- `to_be_measured = True`;
- the real failure it guards against (rule: no limit without a named failure it prevents).

These include the breaker threshold N, the SQLite `busy_timeout`, read page size, WAL byte thresholds, lease length, demo and recovery slot counts, session and sandbox issuance budgets (per address, IPv4 /24, IPv6 prefix and aggregate), the proof-of-work watermark, receipt retention and body size limits.

`GET config` and the README list them with that label. When measurements arrive, each value changes in one place, together with the evidence that set it.

## Consequences

No document, page or test name calls these values measured until a measurement exists.
