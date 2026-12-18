# D3 · Settle into a unique receipt

Status: accepted with the project architecture (G-ARCH). A change to this decision needs the project owner's approval.

## Decision

A worker settles each `Approved` action in one transaction into exactly one receipt: `applied` (with exactly one ledger entry) or `rejected_domain_conflict` (with none). `DomainConflict` is terminal and never retried. There is no `Applying` state (platform ADR 001).

## Consequences

- A kill before the settlement commit leaves nothing partial; a kill after it leaves the whole settlement.
- Operational failures (lock timeouts, I/O errors, bugs) retry with backoff and never write a conflict receipt.
