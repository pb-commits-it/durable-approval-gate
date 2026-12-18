# 0017 · API v1 and visitor sessions: details the architecture leaves open

Status: accepted for the build. Consistent with the architecture's sections 3 and 7, D1, D7, and platform ADRs 002 and 006.

## Decisions

- **The session authority is field-kit's `session/v1`, vendored.** `tools/vendor_field_kit.py` copies `fieldkit/session.py` byte for byte from a named kit commit into `src/approval_gate/_vendor/`, and `VENDORED.json` records the commit and SHA-256. A test fails if the copy is edited. Once the kit is published, a pinned dependency replaces the copy. Until then CI doesn't depend on a sibling checkout.
- **The coordinator validates the cookie itself,** in-process (D1). nginx's `auth_request` calls `/__field/session-check` (204 with `X-Field-Session`, or 401) as an edge check, not as the API's only check.
- **Network identity:** behind nginx on the Unix socket, the address comes only from `X-Field-Client-Addr`, which nginx overwrites with its peer address. Over loopback TCP (local runs) it is the TCP peer. Budget counters and lease sources use the authority's keyed hashes; no raw address is stored.
- **Every mutation** checks the exact `Origin` (403), the session (401) and admission: `closing` and `breaker_open` give 409, an expired sandbox 410, a lock timeout 503 with `retryable: true`. A stale generation gives 409 `stale_generation`, and a closed one 410 `generation_closed`.
- **Approve responses:** 200 for an approval, and also for a repeat of one already recorded. 409 `rejected` with a reason when the line can't be reserved. 409 `conflicting_decision` when the recorded decision was a rejection.
- **Proposals** name an example run and step (`POST actions {client_request_id, run_id, step}`). The server looks up the run's payload, so a visitor can't propose arbitrary amounts or targets. A retry returns the original (200); the same request id with a different run gives 409.
- **Demo leases:** with a free demo slot, 200 and a worker. Without one, 202 and a queued lease, which starts when a demo slot frees. Above the occupancy watermark the request needs a small proof of work (`X-Field-Proof: <nonce>:<solution>`); otherwise it gets 401 with a challenge. Nonces are single use and held in memory, bounded. Where pidfd is missing, the worker controls answer 503 `worker_control_unavailable` with that reason.
- **Kill and restart** answer 202 once the exit is reaped (kill) or the worker has started (restart). With no live owned worker or no valid lease they answer 409 with `demo: incomplete`. An exit not observed in time answers 503 with `demo: incomplete`.
- **Events (SSE):** each push comes from a fresh bounded read of the generation file that ends before anything is sent. Event ids are `<generation>:<seq>`. A reset sends `event: generation` and the stream continues in the new file. Streams are bounded per session and in total (429).
- **Static files** (the console and `seed/v1/initial.json`) are served by nginx in production. In a local run the coordinator serves them from `--web-dir`.
- **Local runs** (`scripts/walkthrough.sh`, `docs/walkthrough.md`) listen on loopback only, and the server refuses any other address. They tick in-process every 60 seconds in place of the systemd timer.
- **Health** reads the coordinator's own state on the event loop's thread. It reports counts only, never identifiers, and goes 503 on unreadable storage, disk high water, a stale tick or an open breaker.
- **Every limit here is in `approval_gate.config`, labelled "to be measured"** (ADR 0014): session lifetime, mint budgets, body size, SSE limits and poll interval, proof-of-work watermark and difficulty, disk high water.
