# Architecture decision records

| ADR | Decision |
|---|---|
| [0001](0001-one-coordinator-process.md) | D1 · One coordinator process |
| [0002](0002-reserve-at-approval.md) | D2 · Reserve at approval |
| [0003](0003-settle-into-a-unique-receipt.md) | D3 · Settle into a unique receipt |
| [0004](0004-per-sandbox-drain-breaker.md) | D4 · Per-sandbox drain breaker |
| [0005](0005-pidfd-only-signalling-and-reaping.md) | D5 · pidfd-only signalling and reaping |
| [0006](0006-one-file-per-sandbox-generation.md) | D6 · One SQLite file per (sandbox, generation) |
| [0007](0007-session-registry-apart-from-the-ledger.md) | D7 · Session registry apart from the ledger, and a static seed |
| [0008](0008-timer-sends-a-tick-only.md) | D8 · The timer sends a tick only |
| [0009](0009-health-through-the-nginx-health-socket.md) | D9 · Health through the nginx health socket |
| [0010](0010-the-proof-runs-in-ci.md) | D10 · The proof runs in CI, never on the server |
| [0011](0011-frontend-stack.md) | D11 · Frontend: TypeScript, Preact and Vite |
| [0012](0012-python-and-sqlite-pins.md) | Python and SQLite pins |
| [0013](0013-local-development-without-pidfd.md) | Local development without pidfd |
| [0014](0014-values-still-to-be-measured.md) | Values still to be measured |
| [0015](0015-ledger-storage-details.md) | Ledger storage details |
| [0016](0016-kill-test-harness.md) | The kill-test harness and its receipts |
| [0017](0017-api-and-sessions.md) | API v1 and visitor sessions |
| [0018](0018-console-on-the-real-api.md) | The console on the real API |
| [0019](0019-deploy-drafts-and-worker-containment.md) | Deploy drafts and worker containment |

D1–D11 come from the project architecture. 0012 onwards fill in detail it leaves open, consistent with it.
