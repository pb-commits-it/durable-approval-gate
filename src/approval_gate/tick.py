"""The tick oneshot run by the systemd timer (D8). It opens no SQLite file and signals nothing."""

from __future__ import annotations

import argparse
from pathlib import Path

from .ctl import send_tick


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send one tick to the coordinator's control socket.")
    parser.add_argument("--socket", type=Path, default=Path("/run/field/durable-approval-gate/ctl.sock"))
    ns = parser.parse_args(argv)
    return 0 if send_tick(ns.socket) else 1


if __name__ == "__main__":
    raise SystemExit(main())
