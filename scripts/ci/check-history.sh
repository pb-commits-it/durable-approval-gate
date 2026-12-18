#!/bin/sh
# Run field-kit's history check (noreply identity, no attribution, no forbidden paths, gitleaks) over every
# commit in the pull request or push. The private name denylist never enters CI.
set -eu
zero=0000000000000000000000000000000000000000
case "${EVENT:?}" in
  pull_request) range="${PR_BASE:?}..${PR_HEAD:?}" ;;
  push)
    if [ "${PUSH_BEFORE:-$zero}" = "$zero" ]; then range="${PUSH_AFTER:?}"; else range="${PUSH_BEFORE}..${PUSH_AFTER:?}"; fi ;;
  *) echo "FAIL: unexpected event ${EVENT}"; exit 1 ;;
esac
for sha in $(printf '%s' "$range" | tr '.' ' '); do
  printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$' || { echo "FAIL: not a commit SHA"; exit 1; }
done
exec python3 scripts/guardrails.py history "$range"
