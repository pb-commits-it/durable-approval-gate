#!/bin/sh
# One-command local run for a walkthrough on a Linux machine (see docs/walkthrough.md).
# Binds to 127.0.0.1 only. State lives in a fresh temporary directory that is removed when this stops,
# so stopping it leaves nothing running and nothing behind.
set -eu
port=${PORT:-8707}
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
state=$(mktemp -d "${TMPDIR:-/tmp}/approval-gate-walkthrough.XXXXXX")
cleanup() { rm -rf "$state"; }
trap cleanup EXIT INT TERM
cd "$root"
uv sync --locked -q
uv run --locked python -m approval_gate.runtime >/dev/null || { echo "runtime requirements not met"; exit 1; }
web=""
if [ -f web/package.json ]; then
  (cd web && npm ci --silent && npm run --silent build)
  uv run --locked python -m approval_gate.seed.export web/dist/seed/v1/initial.json >/dev/null
  web="--web-dir web/dist"
fi
echo "Local run on http://localhost:$port/support/durable-approval-gate/ (loopback only). Ctrl-C stops it."
# shellcheck disable=SC2086
uv run --locked python -m approval_gate.serve --state-dir "$state" --listen "127.0.0.1:$port" \
  --origin "http://localhost:$port" --self-tick 60 $web
