#!/bin/sh
set -eu
cd "$(dirname -- "$0")/.."
[ "$(uv --version | cut -d ' ' -f 2)" = 0.9.26 ] || { echo FAIL; exit 1; }
interpreter=python3
if [ -x .venv/bin/python ]; then interpreter=.venv/bin/python; fi
if [ ! -x .toolchain/guardrails/bin/python ]; then
  uv venv --python "$interpreter" .toolchain/guardrails
fi
uv pip sync --python .toolchain/guardrails/bin/python --require-hashes toolchain/font-requirements.txt
printf '%s\n' PASS
