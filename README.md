# Durable approval gate

**Demo · fictional client · synthetic data.**

An agent proposes a credit. A person approves it. You kill the worker that was about to post it. Nothing is lost and nothing is posted twice.

That is the whole demo. Cotter & Key, a fictional parts distributor, has a support desk where an agent reads tickets and proposes credits and returns. Anything of $500.00 or more waits for a person; anything smaller is approved by policy. The design promise is this: once an approval is acknowledged, it survives a `SIGKILL` of the worker, a restart, a reset of the demo and a restart of the whole service. It ends in exactly one receipt, either applied once to the synthetic ledger or refused with a reason and no ledger change.

## Status

The service, SQLite state machine, operator console (`web/`), standalone `./scripts/walkthrough.sh`, and `21/21` Linux `pidfd` `SIGKILL` crash-recovery verification suite are complete. Public demo deployment on field.drbee.me is pending cutover; nothing is live on the internet yet.

- **Complete in this repository:** the toolchain and runtime check, CI, the decision records, the SQLite state machine and ledger (`src/approval_gate/schema/ledger_v1.sql`, triggers, the approve and settle transactions), the `pidfd` worker supervisor and worker, closure and drain scheduling, the Linux kill-test matrix (`tests/killtest/`), API v1 with `field-kit`'s visitor-session authority, the operator console (`web/`, [ADR 0018](docs/adr/0018-console-on-the-real-api.md)) — whose first view is the static seed and which, after Start the demo, shows only what the API and the event stream report — standalone `./scripts/walkthrough.sh`, and the deployment unit and nginx drafts (`deploy/`, drafts only; deploying is a separate, approved step).
- **Kill tests: 21 of 21 cases passed in push CI on `main`** ([CI run 50402207362](https://github.com/pb-commits-it/durable-approval-gate/actions/runs/50402207362), commit `1dfad84`, GitHub-hosted Ubuntu 22.04, ext4). `src/approval_gate/schema/ledger_v1.sql`, `src/approval_gate/ledger.py`, `src/approval_gate/worker.py`, `src/approval_gate/supervisor.py`, and `tests/killtest/` are unchanged from `1dfad84` across subsequent console, receipt, walkthrough, and CI commits through `main` (`727a97a`), and the `killtest` job runs in GitHub Actions on every pull request and every push to `main` (including [CI run 50431942324](https://github.com/pb-commits-it/durable-approval-gate/actions/runs/50431942324) on `727a97a`, `21/21` passed). The proof summary is computed from the committed receipts of push runs on `main` only (`proof/receipts/`, ADR 0016); see Results.
- **The agent's proposals are example proposals,** fixed and written for this demo. No model runs anywhere in it. Real recordings come later as recorded-run bundles, and the labels change because the data changes.

## What's real and what's an example

| Real, whenever the service runs | Example |
|---|---|
| The gate, the policy, reservations, approvals and rejections, worker processes, `SIGKILL` and restart (Linux), the ledger, receipts, the event log, reset and expiry | The agent's proposals ("Example proposals") |

Every account, order, amount and ticket is synthetic, from a fixed seed (`src/approval_gate/seed/`).

## The problem

An agent that can move money needs a person in the loop for the large amounts, and the loop has to hold when things crash. The usual failure is a gap between "approved" and "posted": the process dies after the approval but before the effect, and on restart the system either forgets the approval or applies it twice. A visitor should be able to cause that crash themselves, with a real `SIGKILL`, and check the result.

## Constraints

- **One small shared host.** One coordinator process, SQLite, and no extra daemons. Kubernetes never runs on the server.
- **Public and anonymous.** Visitors get an anonymous session cookie with budgets per address and per network, and no `GET` ever creates state.
- **Honest by construction.** Nothing on screen may claim a state the server doesn't hold.

## Architecture

```mermaid
flowchart LR
  B[Browser console] -- HTTPS --> N[nginx]
  N -- seed/v1 static --> B
  N -- api/v1 + session, Unix socket --> C
  subgraph C[Coordinator process]
    A[API v1] --- S[Session authority]
    A --- K[Closure and drain scheduler]
    K --- P[pidfd supervisor]
  end
  P -- spawn, pidfd_send_signal, waitid --> W1[Worker]
  P --> W2[Drain worker]
  T[systemd tick timer] -- one message, ctl.sock --> C
  C -- one file per sandbox and generation --> L[(SQLite WAL, STRICT, triggers)]
  W1 --> L
  W2 --> L
```

- **Approval** (`src/approval_gate/ledger.py`): one `BEGIN IMMEDIATE` transaction checks the payload digest, the generation and the deadline, reserves the line's capacity, and records the decision. If the line can't be reserved, the action is `Rejected` with a reason.
- **Settlement** (`src/approval_gate/worker.py`): one transaction consumes the reservation and writes the receipt, the ledger entry and the balance (`Applied`). Or it releases the reservation and writes a conflict receipt with no ledger change (`DomainConflict`). There is no in-between state.
- **Kill and restart** (`src/approval_gate/supervisor.py`): the worker is spawned with `close_fds=True` and held by a Linux pidfd. It is signalled only through that pidfd and reaped with `waitid(P_PIDFD)`. There is no PID fallback.
- **Reset and expiry** (`src/approval_gate/coordinator.py`): close the generation, kill and reap its demo worker, drain every approval, run `wal_checkpoint(TRUNCATE)`, then advance. Each step is idempotent, and restart reconciliation resumes whichever step was interrupted.
- **Triggers** (`src/approval_gate/schema/ledger_v1.sql`) hold the invariants independently of the code: append-only receipts, events and ledger entries; only the five transitions; no approval after closure; reservation capacity.

## Decisions

The decision records are in [`docs/adr/`](docs/adr/README.md): D1–D11 from the project architecture, and 0012 onward for the detail it leaves open.

## Results

**Kill tests: 21 of 21 cases passed in one push run on `main`.** That's [CI run 50402207362](https://github.com/pb-commits-it/durable-approval-gate/actions/runs/50402207362) at commit `1dfad84`, on a GitHub-hosted Ubuntu 22.04 runner with ext4 (kernel 6.8.0-1077-azure, SQLite 3.55.0, Python 3.12.16); `src/approval_gate/schema/ledger_v1.sql`, `src/approval_gate/ledger.py`, `src/approval_gate/worker.py`, `src/approval_gate/supervisor.py`, and `tests/killtest/` are unchanged from `1dfad84` through `main` (`727a97a`, where [CI run 50431942324](https://github.com/pb-commits-it/durable-approval-gate/actions/runs/50431942324) also passed `21/21`). The run's 21 receipts are committed byte for byte in `proof/receipts/`, and `tools.proof` computes every number from them: 21 receipts counted, none left out, none invalid; 28 acknowledged approvals, 0 invariant violations. Recompute it with `uv run --locked python -m tools.proof proof/receipts out.json`. It's one run on one kind of runner, not a failure rate. Failed runs stay in the count, and pull-request, local or older runs are listed but never counted.

- **Operating limits are to be measured** (memory, budgets, lease and retention times). Until then the configuration uses conservative values, each labelled as such (`GET api/v1/config`, ADR 0014).
- **Lighthouse scores for the console are to be measured.**

## What didn't work, and what changed

- **macOS has no pidfd.** The service runs there, but kill and restart refuse instead of falling back to PIDs, so a local Mac run can't demonstrate the crash. Kill-and-restart walkthroughs run on Linux (`docs/walkthrough.md`), and kill-test results come only from Linux CI.
- **`INSERT OR REPLACE` could get around the delete triggers.** With SQLite's `recursive_triggers` off (the default), `REPLACE` deletes a row without firing them. A review found it could reopen a closed generation. Every connection now turns recursive triggers on, and every write checks that it is on.
- **The first workflow checker had holes:** YAML 1.1 booleans, duplicate keys, nested local actions, and escaped `secrets`. It now parses strictly and checks workflows and actions as what their callers expect.
- **The first state-machine model test rarely reached a settlement conflict,** so it missed broken conflict code. It now aims outside returns at reserved lines, checks order lines every step, and is mutation-checked.

## Run it

```sh
uv sync --locked                                   # only the pinned interpreter (toolchain/)
uv run --locked ruff check . && uv run --locked mypy && uv run --locked pytest
scripts/walkthrough.sh                             # a local run, loopback only; docs/walkthrough.md
```

The console's checks (Node 24.8.0) are in [`web/README.md`](web/README.md):

```sh
cd web && npm ci --ignore-scripts && npm run lint && npm run typecheck && npm test && npm run build
```

Tests that need Linux (pidfd) are skipped by name on other systems and reported as skipped. `tests/local/` kills real worker processes at each settlement pause point on any POSIX system, as a development check.

On Linux the local run uses the real pidfd supervisor. On macOS the service runs, but no worker can start, because there's no pidfd and no fallback: kill and restart refuse, and approved actions stay `Approved`.

## Repository guardrails

`.githooks/`, `scripts/guardrails.py` and `python/fieldkit/name_check.py` come from `field-kit` and check the commit identity and attribution locally. CI runs the same history check, a secret scan, lint, types, tests, the wheel build and the Linux kill-test matrix, every action pinned to a commit.

## Licence

The code is MIT-licensed (`LICENSE`). The vendored fonts in `web/src/vendor/field-kit-design/fonts/` keep their own licence, the SIL Open Font License 1.1, with the licence texts beside them in `fonts/licenses/`.
