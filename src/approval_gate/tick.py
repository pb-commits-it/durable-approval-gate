"""The tick oneshot run by the systemd timer (D8). It opens no SQLite file and signals nothing.

Exit 0 when the coordinator acknowledged the tick; 1 when it refused or couldn't be reached.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .ctl import send_tick


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send one tick to the coordinator's control socket.")
    parser.add_argument("--socket", type=Path, default=Path("/run/field/durable-approval-gate/ctl.sock"))
    ns = parser.parse_args(argv)
    try:
        return 0 if send_tick(ns.socket) else 1
    except OSError as exc:
        print(f"tick not delivered: {exc.strerror or exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
