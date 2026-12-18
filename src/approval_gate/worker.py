"""The worker: a fresh process that settles one (sandbox, generation)'s approved actions (D3, D5).

The supervisor starts it with ``exec`` and ``close_fds=True``, records its ``worker_run`` row, then writes that
row's id as the first line on the worker's stdin. Only then does the worker open its own SQLite connection, so it
never inherits one. Each settlement is one transaction (``Ledger.settle_next``).

- ``--mode drain`` settles every approved action, then exits 0.
- ``--mode demo`` keeps running between approvals: it settles what's there, then waits for a ``wake`` line on
  stdin, re-checking at the poll interval. End of stdin means the coordinator is gone, and the worker exits.

Exit codes: 0 done; 75 an operational failure (the coordinator counts it toward the sandbox's breaker and
retries with backoff); 66 no start line (the coordinator went away before the handshake). Nothing here ever
writes a conflict receipt for an operational failure.
"""

from __future__ import annotations

import argparse
import json
import select
import sys
from pathlib import Path
from typing import BinaryIO

from . import config, db
from .ledger import Ledger, SettleHooks, utc_now

EXIT_DONE = 0
EXIT_NO_START = 66
EXIT_OPERATIONAL = 75


def _log(**fields: object) -> None:
    print(json.dumps(fields, sort_keys=True), file=sys.stderr, flush=True)


def run(
    ledger_path: Path,
    *,
    instance: str,
    mode: str,
    stdin: BinaryIO,
    hooks: SettleHooks | None = None,
    poll_ms: int = config.WORKER_POLL.value,
) -> int:
    first = stdin.readline()
    if not first.strip():
        return EXIT_NO_START
    worker_run_id = int(first)
    try:
        led = Ledger.open(ledger_path)
    except db.StorageError as exc:
        _log(instance=instance, error="open_failed", detail=str(exc))
        return EXIT_OPERATIONAL
    with led:
        while True:
            try:
                settled = led.settle_next(worker_run_id=worker_run_id, now=utc_now(), hooks=hooks)
            except db.StorageError as exc:
                _log(instance=instance, error=type(exc).__name__, detail=str(exc))
                return EXIT_OPERATIONAL
            if settled is not None:
                continue
            if mode == "drain":
                return EXIT_DONE
            ready, _, _ = select.select([stdin], [], [], poll_ms / 1000)
            if ready and not stdin.readline():
                return EXIT_DONE


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Settle one generation's approved actions.")
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--mode", choices=["demo", "drain"], required=True)
    ns = parser.parse_args(argv)
    return run(ns.ledger, instance=ns.instance, mode=ns.mode, stdin=sys.stdin.buffer)


if __name__ == "__main__":
    raise SystemExit(main())
