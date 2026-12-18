# D6 · One SQLite file per (sandbox, generation)

Status: accepted with the project architecture (G-ARCH). A change to this decision needs the project owner's approval.

## Decision

Each mutated (sandbox, generation) gets its own SQLite file in WAL mode with `STRICT` tables. Reset and expiry follow a five-step closure order:

1. close admission in the old generation's file under `BEGIN IMMEDIATE` and expire `Waiting` actions (the authoritative closure point);
2. disable kill and restart, reap the demo worker through its pidfd, release the slot after the reap, and hand `Approved` work to a recovery slot;
3. drain every `Approved` action to `Applied` or `DomainConflict`;
4. stop writers, end readers, run `PRAGMA wal_checkpoint(TRUNCATE)` and check the result (WAL and SHM files are never deleted to get past a busy checkpoint);
5. advance the coordinator pointer (reset) or mark the sandbox inactive (expiry).

## Consequences

There is no transaction across the two files; restart reconciliation resumes a closed, unadvanced generation and never picks fresh state.
