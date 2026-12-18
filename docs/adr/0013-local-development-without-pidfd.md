# 0013 · Local development on a system without pidfd

Status: accepted for the build. It applies D5 to development machines and changes no decision.

## Context

D5 allows no fallback when pidfd is unavailable. macOS has no `os.pidfd_open`, no `signal.pidfd_send_signal` and no `os.P_PIDFD`. Development also happens on systems like that, and the Linux-only checks run in GitHub Actions.

## Decision

- On a system without pidfd the supervisor refuses to start workers, and kill and restart return the documented refusal. There is no development-only fallback, because a fallback would be exactly the path D5 forbids.
- That refusal is negative control N3 ("pidfd unavailable, refused with no PID fallback"), so N3 runs on macOS as well as Linux.
- Tests that need pidfd carry the `linux_only` marker. Elsewhere they are **skipped, named, and counted as skipped**, never as passed (`tests/conftest.py`).
- Settlement atomicity can be exercised on macOS by killing a plain worker process with a real `SIGKILL` from the test harness (not through the supervisor). Those runs are development evidence about this code on APFS. They are labelled as local macOS runs and never written as `approval-gate.killtest.v1` CI receipts.

## Consequences

The local console shows approvals, policy, the ledger and receipts; its worker controls say plainly that they need Linux. Kill-and-restart results come only from Linux CI.
