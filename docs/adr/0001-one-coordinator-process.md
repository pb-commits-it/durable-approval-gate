# D1 · One coordinator process

Status: accepted with the project architecture (G-ARCH). A change to this decision needs the project owner's approval.

## Context

The service needs an HTTP API, the visitor-session authority, a worker supervisor, closure and drain scheduling, and health. The host runs one server worker per live service plus admitted children (platform ADR 005).

## Decision

One coordinator process (uvicorn with one server worker, on a Unix socket) holds five modules: API v1, the session authority from `field-kit`, the worker supervisor, the closure and drain scheduler, and the health aggregator. Workers are its children and run as the same user.

## Consequences

- The coordinator is the only process that spawns, signals or reaps workers, and it owns the child registry.
- There is no second server process for this project.

Rejected: a separate supervisor service under a second user. It would be a second server process, and the API needs ledger write access anyway, so it buys little.
