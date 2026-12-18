# D5 · pidfd-only signalling and reaping

Status: accepted with the project architecture (G-ARCH). A change to this decision needs the project owner's approval.

## Decision

The supervisor spawns each worker with `exec` and `close_fds=True`, holds a pidfd for that exact child, signals only through `signal.pidfd_send_signal`, waits for the pidfd to become readable, reaps with `os.waitid(os.P_PIDFD, pidfd, os.WEXITED)`, records signal, pid and start ticks, closes the pidfd, and only then releases the slot.

There is no fallback. If `pidfd_open` is unavailable or an exit isn't observed, the demonstration fails closed. Nothing calls `waitpid(-1)` or installs a reaping `SIGCHLD` handler, and workers don't go through asyncio's subprocess helpers, which would reap them.

## Consequences

- The kill endpoint takes no body: the coordinator resolves the worker from the session's sandbox and generation.
- On a system without pidfd (macOS, for example) kill and restart are refused. ADR 0013 covers local development.
