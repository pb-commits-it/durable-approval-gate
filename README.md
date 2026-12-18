# Durable approval gate

**Demo · fictional client · synthetic data.**

An agent proposes a credit. A person approves it. You kill the worker that was about to post it. Nothing is lost and nothing is posted twice.

That is the whole demo. The support desk of Cotter & Key, a fictional parts distributor, gets credit and return proposals from an agent reading support tickets. Anything of $500.00 or more waits for a person; anything smaller is approved by policy. The design promise: once an approval is acknowledged, it survives a `SIGKILL` of the worker, a restart, a reset of the demo and a restart of the whole service, and it ends in exactly one receipt, either applied once to the synthetic ledger or refused with a reason and no ledger change. The kill tests (planned, in Linux CI) exist to check that promise.

## Status

In development, built in slices. So far: the toolchain, the runtime check, CI, the decision records, the SQLite ledger (schema, triggers, the approve and settle transactions), the pidfd worker supervisor, the worker, the coordinator's closure and drain scheduling, the Linux kill-test matrix, API v1 with field-kit's visitor-session authority, the console (`web/`, [ADR 0018](docs/adr/0018-console-on-the-real-api.md)), which runs on API v1: its first view is the static seed, and after Start the demo everything on it comes from the API and the event stream, and the deploy drafts (`deploy/`, drafts only; deploying is a separate, approved step). The kill-test matrix has not run yet: it needs Linux, and runs in CI once the repository exists. Nothing is deployed and nothing is live on the internet. The kill-test results are **to be measured**: they come only from the Linux CI matrix, which hasn't run yet. The agent's proposals will be fixed examples written for this demo; no model runs anywhere in it.

## What's real and what's an example

| Real, when the service runs | Example |
|---|---|
| The gate, the policy, reservations, approvals, worker processes, `SIGKILL` and restart, the ledger, receipts and the event log | The agent's proposals: fixed example runs, labelled "Example proposals" |

Every account, order, amount and ticket is synthetic, from a fixed seed (`src/approval_gate/seed/`).

## Run the checks

```sh
uv sync --locked                                   # installs only the pinned interpreter (toolchain/)
uv run --locked ruff check . && uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked python -m tools.check_workflows     # the CI rules: pinned actions, permissions, runners
uv run --locked pytest
uv run --locked python -m approval_gate.runtime     # the interpreter and SQLite build this would run on
```

The console's checks (Node 24.8.0) are in [`web/README.md`](web/README.md):

```sh
cd web && npm ci --ignore-scripts && npm run lint && npm run typecheck && npm test && npm run build
```

Tests that need Linux (pidfd) are skipped by name on other systems and reported as skipped. `tests/local/` kills real worker processes at each settlement pause point on any POSIX system, as a development check; kill-test results come only from the Linux CI matrix (`tests/killtest/`).

## How it's built to hold

The design, being built slice by slice; the depth is in [`docs/adr/`](docs/adr/README.md):

- one coordinator process supervises workers through Linux pidfds, with no fallback (D1, D5);
- an approval reserves capacity in the same SQLite transaction that records it (D2);
- settlement writes each approval's one unique receipt, with every effect, in one transaction, with no in-between state to get stuck in (D3);
- SQLite triggers hold the invariants the code isn't trusted with alone;
- reset and expiry close a generation, drain its approvals, checkpoint the WAL and only then move on (D6).

## Run it locally

```sh
scripts/walkthrough.sh   # loopback only; see docs/walkthrough.md
```

On Linux this runs the real pidfd supervisor. On macOS the service runs, but no worker can start, because there's no pidfd and no fallback: kill and restart refuse, and approved actions stay `Approved`.

## Repository guardrails

`.githooks/`, `scripts/guardrails.py` and `python/fieldkit/name_check.py` are installed from `field-kit`. They check the commit identity and attribution locally; CI runs the same history check on every pull request.

## Licence

The code is MIT-licensed (`LICENSE`). The vendored fonts in `web/src/vendor/field-kit-design/fonts/` keep their own licence, the SIL Open Font License 1.1, with the licence texts beside them in `fonts/licenses/`.
