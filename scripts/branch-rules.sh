#!/usr/bin/env bash
# Single source of truth for the naming convention and which head may merge into which base.
# Usage: branch-rules.sh <head-branch> <base-branch>
#   env EXPECTED_TARGET (optional): the environment branch the work branch was created from
#   (qa, uat or main, read from its Deployment Request in the DEV org). Without it the type decides:
#   feature -> qa, bugfix -> qa or uat, hotfix -> main.
# Exit 0 = allowed. Exit 1 = rejected, with the reason printed (used as the PR check message).
set -uo pipefail
HEAD="$1"; BASE="$2"; EXPECTED="${EXPECTED_TARGET:-}"

# Environment-to-environment PRs (release promotion and back-merge)
case "$HEAD>$BASE" in
  "qa>uat"|"uat>main") echo "OK: release promotion $HEAD -> $BASE"; exit 0;;
  "uat>qa"|"main>uat") echo "OK: back-merge $HEAD -> $BASE"; exit 0;;
esac

# <type>/<STORY>-<RELEASE>, for example feature/ABSC-2345-R24.3
RE='^(feature|bugfix|hotfix)/[A-Z][A-Z0-9]*-[0-9]+-R[0-9]+(\.[0-9]+)*$'
if [[ ! "$HEAD" =~ $RE ]]; then
  echo "Branch name '$HEAD' fails the naming convention."
  echo "Use <type>/<STORY>-<RELEASE>: type feature|bugfix|hotfix, story number in capitals like ABSC-2345,"
  echo "release like R1, R1.1 or R24.3. Example: feature/ABSC-2345-R24.3"
  exit 1
fi
TYPE="${BASH_REMATCH[1]}"

case "$TYPE" in
  feature) ALLOWED="qa";;
  bugfix)  ALLOWED="qa uat";;
  hotfix)  ALLOWED="main";;
esac
if [[ -n "$EXPECTED" ]]; then
  [[ " $ALLOWED " == *" $EXPECTED "* ]] || { echo "A $TYPE branch cannot target $EXPECTED. Allowed: feature->qa, bugfix->qa|uat, hotfix->main."; exit 1; }
  if [[ "$EXPECTED" != "$BASE" ]]; then
    echo "Branch '$HEAD' was created from '$EXPECTED' and may only merge into '$EXPECTED', not '$BASE'."
    exit 1
  fi
elif [[ " $ALLOWED " != *" $BASE "* ]]; then
  echo "A $TYPE branch may only merge into: ${ALLOWED// / or }, not '$BASE'."
  exit 1
fi
echo "OK: $HEAD -> $BASE"
