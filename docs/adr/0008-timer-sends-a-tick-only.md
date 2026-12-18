# D8 · The timer sends a tick only

Status: accepted with the project architecture. Changing this decision means changing the architecture.

## Decision

A systemd timer's oneshot writes one fixed message to the coordinator's control socket. It opens no SQLite file and signals nothing. The coordinator checks the peer's uid with `SO_PEERCRED` and does the expiry and checkpoint work itself, under a watchdog.
