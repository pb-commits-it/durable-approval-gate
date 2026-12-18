#!/bin/sh
# Run field-kit's history check (noreply identity, no attribution, no forbidden paths, gitleaks) over every
# commit in the pull request or push. The private name denylist never enters CI.
set -eu
export LC_ALL=C  # character classes below must not depend on the caller's locale
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
zero=0000000000000000000000000000000000000000

sha() {  # sha NAME VALUE [allow-zero]: exactly 40 lowercase hex characters, and not all zeros unless allowed
  case "$2" in *[!0123456789abcdef]*|"") echo "FAIL: $1 is not a 40-hex commit SHA"; exit 1 ;; esac
  [ "${#2}" -eq 40 ] || { echo "FAIL: $1 is not a 40-hex commit SHA"; exit 1; }
  if [ "$2" = "$zero" ] && [ "${3:-}" != allow-zero ]; then echo "FAIL: $1 is the zero SHA"; exit 1; fi
}

case "${EVENT:-}" in
  pull_request)
    sha PR_BASE "${PR_BASE:-}"
    sha PR_HEAD "${PR_HEAD:-}"
    range="${PR_BASE}..${PR_HEAD}" ;;
  push)
    sha PUSH_AFTER "${PUSH_AFTER:-}"
    sha PUSH_BEFORE "${PUSH_BEFORE:-$zero}" allow-zero
    if [ "${PUSH_BEFORE:-$zero}" = "$zero" ]; then range="${PUSH_AFTER}"; else range="${PUSH_BEFORE}..${PUSH_AFTER}"; fi ;;
  *) echo "FAIL: unexpected event '${EVENT:-}'"; exit 1 ;;
esac
# GUARDRAILS_PYTHON is the environment scripts/setup-guardrail-tools.sh made (it has the font tools).
exec "${GUARDRAILS_PYTHON:-python3}" "$here/../guardrails.py" history "$range"
