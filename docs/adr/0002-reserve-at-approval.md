# D2 · Reserve at approval

Status: accepted with the project architecture. Changing this decision means changing the architecture.

## Decision

The approval transaction inserts a reservation, and a trigger checks it against the order line's remaining capacity. An approval that can't reserve ends in `Rejected` with a reason, and nothing is reserved (platform ADR 001).

## Consequences

- Available credit excludes committed credits and live reservations; a return line can't hold two live return reservations.
- A successful approval response means the reservation and the `Approved` row have committed.
