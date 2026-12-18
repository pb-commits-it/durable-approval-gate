# D9 · Health through the nginx health socket

Status: accepted with the project architecture. Changing this decision means changing the architecture.

## Decision

The coordinator aggregates health by querying nginx's private health-routing listener at `/run/field-health/nginx.sock`. The directory is provisioned by `tmpfiles.d` and listed in the unit's `ReadWritePaths=` so `connect()` works under `ProtectSystem=strict`. The public `/healthz` returns 200 or 503 with no identifiers.

## Consequences

Linux CI checks the socket's group and mode after an nginx reload; until that runs, it is **to be measured**.
