# 0016 · The kill-test harness and its receipts

Status: accepted for the build. It fills in how D5 and D10 are tested, consistent with the architecture's section 8. **The Linux matrix has not run yet:** it needs GitHub Actions, and the repository isn't published, so every kill-test result is still to be measured.

## Decisions

- **Pause points are a seam, not a feature.** `Ledger.settle_next` takes an optional hooks object called before the settlement transaction begins, just before its commit, and just after it. The production worker passes none. The test build of the worker (`tests/killtest/paused_worker.py`) blocks at a named point until it is killed. CI's build job refuses a wheel that carries test code or pause points (`tools/check_release.py`).
  - With hooks, a settlement transaction begins only after `before_begin` was called for Approved work that the same pass saw. An approval that commits between that check and `BEGIN IMMEDIATE` waits for the next pass (the wake or the poll). Before this rule, a worker whose first pass overlapped the approval settled it without ever reaching `apply.before_begin`, and K2 waited for a pause point that would never come. That happened in CI run 50351813212 on a slow runner, and it reproduces locally on macOS (about 1 run in 100 with the approval timed around the worker's start). The production worker passes no hooks, so its path is unchanged.
- **Two kinds of kill run, kept apart.**
  - *Kill-test matrix* (`tests/killtest/`, Linux only): the real coordinator and pidfd supervisor, real `SIGKILL` through the pidfd, the section 8 SQL invariants. Each run writes an `approval-gate.killtest.v1` receipt, passed or failed. Only these receipts feed the proof page.
  - *Local SIGKILL checks* (`tests/local/`, any POSIX system): the test kills a plain worker process at each pause point. They check the settlement transaction boundary during development and write no receipt.
- **Receipts** record raw observations (pids, start ticks, signals, approve responses, invariant results, worker runs), the acknowledged approvals, the runtime report, kernel, the filesystem type under the test's directory, the commit and the CI run (or `null` with the reason). The `expected` field says what a correct system does in that case: `settled`, `refused` or `incomplete`. A negative control passes when it is refused or reported incomplete.
- **ext4 is checked, not assumed.** The CI job fails unless `findmnt` reports ext4 for the test directory, and every receipt carries the filesystem type it ran on.
- **Exit not observed (N2)** is exercised with an observation timeout of zero: the kill is reported incomplete and the slot stays held until the exit is actually reaped.
- **Coordinator logic** (closure order, breaker, reconciliation) is also tested on any system with an in-process stand-in for the supervisor (`tests/fakes.py`), which starts no processes. Those tests make no claim about process control.
