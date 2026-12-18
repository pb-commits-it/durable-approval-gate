#!/bin/sh
# One-command local run for a walkthrough on a Linux machine (see docs/walkthrough.md).
# Binds to 127.0.0.1 only. State lives in a fresh temporary directory that is removed when this stops,
# so stopping it (Ctrl-C, or kill -TERM on this script) leaves nothing running and nothing behind.
set -eu
port=${PORT:-8707}
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
state=$(mktemp -d "${TMPDIR:-/tmp}/approval-gate-walkthrough.XXXXXX")
server=""

stop() {
  # The server stops its workers and closes open event streams itself; wait for it before removing its state.
  if [ -n "$server" ] && kill -0 "$server" 2>/dev/null; then
    kill -TERM "$server" 2>/dev/null || true
    wait "$server" 2>/dev/null || true
  fi
  server=""
  rm -rf "$state"
}
trap 'stop' EXIT
trap 'stop; trap - EXIT; exit 130' INT
trap 'stop; trap - EXIT; exit 143' TERM

cd "$root"
uv sync --locked -q
python=$root/.venv/bin/python
"$python" -m approval_gate.runtime >/dev/null || { echo "runtime requirements not met"; exit 1; }
web=""
if [ -f web/package.json ]; then
  (cd web && npm ci --ignore-scripts --silent && npm run --silent build)
  "$python" -m approval_gate.seed.export web/dist/seed/v1/initial.json >/dev/null
  # The Proof screen reads this summary, computed from the committed receipts (proof/README.md).
  if [ -d proof/receipts ] && [ -f tools/proof.py ]; then
    "$python" -m tools.proof proof/receipts web/dist/proof/approval-gate.proof.v1.json >/dev/null
  fi
  web="--web-dir web/dist"
fi
echo "Local run on http://localhost:$port/support/durable-approval-gate/ (loopback only). Ctrl-C stops it."
# The server runs as a tracked child, so a signal to this script reaches it at once (a shell runs its traps
# only after the foreground command returns). It is started directly, with no wrapper process in between.
# shellcheck disable=SC2086
"$python" -m approval_gate.serve --state-dir "$state" --listen "127.0.0.1:$port" \
  --origin "http://localhost:$port" --self-tick 60 $web &
server=$!
status=0
wait "$server" || status=$?
server=""
exit "$status"
