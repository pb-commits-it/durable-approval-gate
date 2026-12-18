# Walkthrough runbook

A local run of the whole service (the API, the session authority, the real pidfd supervisor and its worker processes, and the console) on one Linux machine, for a person to watch through an SSH port-forward. Nothing is deployed and nothing listens beyond loopback. This is a local run; nothing about it is live on the internet.

## Needs

- Linux with pidfd (kernel 5.3 or later; `os.pidfd_open` present). On macOS the service runs, but no worker can start, by design (ADR 0005, 0013): kill and restart refuse, the seed's policy approvals stay `Approved`, and a reset with approved work waits in `closing` (with an alarm, and no breaker count) until a worker could drain it.
- `uv` 0.9.26 and, for the console, Node 24.8.0. `uv` installs the pinned Python 3.12.12 itself.
- A checkout of this repository at the commit being shown.

## Start

```sh
scripts/walkthrough.sh            # PORT=8707 by default
```

It installs the locked dependencies, checks the runtime, builds the console if `web/` exists, writes the static first view, and starts the coordinator on `127.0.0.1:$PORT` with a fresh temporary state directory. In this local run the coordinator ticks itself every 60 seconds; in production a systemd timer sends the tick instead (D8).

## Watch it from another machine

```sh
ssh -N -L 8707:127.0.0.1:8707 <the Linux machine>
```

Then open `http://localhost:8707/support/durable-approval-gate/` in Chrome or Firefox. The session cookie is `Secure`, and both browsers accept `Secure` cookies on `http://localhost`. If a browser refuses it, restart with `--localhost-cookie-without-secure` added to the last line of the script. That flag works only on loopback with an `http://localhost:<port>` origin.

## What to try

1. **Start the demo.** This mints the visitor session and creates the sandbox. Policy approves the examples under $500.00, and a short-lived recovery worker settles them before the sandbox is shown, so every view starts from the same settled state. One of them settles as a `DomainConflict`, because the seed's line was returned elsewhere. Anything at or above $500.00 waits for a person.
2. **Start a worker.** This takes a demo lease and starts a dedicated worker process, which stays up until the lease ends.
3. **Approve a waiting credit.** The worker applies it at once: one receipt and one ledger entry.
4. **Kill the worker.** The process gets a real `SIGKILL` through its pidfd, and the event log shows `signal 9` with the pid and start ticks.
5. **Approve another waiting credit** while the worker is dead. It is saved as `Approved` and held.
6. **Restart the worker.** The held credit is applied exactly once.
7. **Reset.** The generation closes, its approvals drain, the WAL is checkpointed, and generation 2 starts.

## Stop

Press Ctrl-C in the terminal running the script, or send it `SIGTERM` (`kill -TERM <script pid>`). Open console tabs don't hold the stop up: their event streams end at once (`event: end`), and anything still open after 5 seconds is cancelled. Shutdown then kills and reaps every worker through its pidfd, and the script removes its state directory. Workers run in their own session, so the terminal's Ctrl-C reaches only the server, which stops them. To check that nothing is left:

```sh
pgrep -f approval_gate.serve || echo "nothing running"
ls "${TMPDIR:-/tmp}" | grep approval-gate-walkthrough || echo "no state left"
```

Close the SSH tunnel with Ctrl-C as well.
