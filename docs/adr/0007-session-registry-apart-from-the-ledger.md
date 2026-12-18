# D7 · Session registry apart from the ledger, and a static seed

Status: accepted with the project architecture (G-ARCH). A change to this decision needs the project owner's approval.

## Decision

The visitor-session registry is its own file with its own schema version (`session/v1/registry.db`), outside the approval ledger's `ledger/v1/` namespace, so a schema-major drain of the ledger never blocks session validation for other projects. The first console view is a static file (`seed/v1/initial.json`) served without a session.

## Consequences

No `GET` creates anything: sessions are minted only by an explicit `POST /session/`.
