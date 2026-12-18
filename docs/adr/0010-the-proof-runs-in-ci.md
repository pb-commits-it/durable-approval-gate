# D10 · The proof runs in CI, never on the server

Status: accepted with the project architecture (G-ARCH). A change to this decision needs the project owner's approval.

## Decision

The kill-test matrix runs in GitHub Actions on Ubuntu 22.04 with the pinned runtime, on a filesystem checked as ext4. Each run writes an `approval-gate.killtest.v1` receipt with raw observations. The proof page recomputes every number from those receipts and keeps failed runs.

## Consequences

Until CI has produced receipts, every kill-test figure reads **to be measured**.
