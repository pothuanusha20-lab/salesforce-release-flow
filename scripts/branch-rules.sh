#!/usr/bin/env bash
# Single source of truth for the naming convention and which head may merge into which base.
# Usage: branch-rules.sh <head-branch> <base-branch>
# Exit 0 = allowed. Exit 1 = rejected, with the reason printed (used as the PR check message).
set -uo pipefail
HEAD="$1"; BASE="$2"

# Environment-to-environment PRs (release promotion and back-merge)
case "$HEAD>$BASE" in
  "qa>uat"|"uat>main") echo "OK: release promotion $HEAD -> $BASE"; exit 0;;
  "uat>qa"|"main>uat") echo "OK: back-merge $HEAD -> $BASE"; exit 0;;
esac

RE='^(feature|bugfix|hotfix)/(qa|uat|main)/[a-z0-9]+(-[a-z0-9]+)*$'
if [[ ! "$HEAD" =~ $RE ]]; then
  echo "Branch name '$HEAD' fails the naming convention."
  echo "Use <type>/<target>/<short-description>: type feature|bugfix|hotfix, target qa|uat|main,"
  echo "lowercase words joined by hyphens. Example: bugfix/uat/case-comment-report"
  exit 1
fi
TYPE="${BASH_REMATCH[1]}"; TARGET="${BASH_REMATCH[2]}"

case "$TYPE:$TARGET" in
  feature:qa|bugfix:qa|bugfix:uat|hotfix:main) ;;
  *) echo "A $TYPE branch cannot target $TARGET. Allowed: feature->qa, bugfix->qa|uat, hotfix->main."; exit 1;;
esac

if [[ "$TARGET" != "$BASE" ]]; then
  echo "Branch '$HEAD' was created from '$TARGET' and may only merge into '$TARGET', not '$BASE'."
  exit 1
fi
echo "OK: $HEAD -> $BASE"
