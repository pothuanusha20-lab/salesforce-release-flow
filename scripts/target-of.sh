#!/usr/bin/env bash
# Prints the environment branch (qa, uat, main) that a work branch merges back into:
# its Deployment Request in the DEV org, or else the type (feature -> qa, hotfix -> main).
# Usage: target-of.sh <work-branch>
set -uo pipefail
BRANCH="$1"
T=$(python3 "$(dirname "$0")/sfapi.py" target "$BRANCH" 2>/dev/null | tail -1)
if [[ -z "$T" ]]; then
  case "$BRANCH" in feature/*) T=qa;; hotfix/*) T=main;; backmerge/*-into-*) T="${BRANCH#backmerge/}"; T="${T#*-into-}"; T="${T%%-*}";; *) T="";; esac
fi
[[ -n "$T" ]] || { echo "Cannot tell which environment $BRANCH is for (bug fixes need their Deployment Request)." >&2; exit 1; }
echo "$T"
