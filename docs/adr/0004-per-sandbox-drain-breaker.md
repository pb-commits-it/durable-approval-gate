# D4 · Per-sandbox drain breaker

Status: accepted with the project architecture. Changing this decision means changing the architecture.

## Decision

After N consecutive operational failures in one sandbox, that sandbox's admission closes: no new actions, generations or demo leases. Its accepted work is kept and the scheduler yields the retry slot, so other sandboxes keep running. Only host RAM or disk/inode high water refuses admission globally (platform ADRs 001, 005, 008).

## Consequences

N is **to be measured**; until then the configured value is conservative and labelled as such (ADR 0014).
