#!/usr/bin/env bash
# Single source of truth for the naming convention and which head may merge into which base.
# Usage: branch-rules.sh <head-branch> <base-branch>
#        branch-rules.sh --name <head-branch>      (naming convention only)
#   env EXPECTED_TARGET (optional): the environment branch the work branch was created from
#   (qa, uat or main, read from its Deployment Request in the DEV org). Without it the type decides:
#   feature -> qa, bugfix -> qa or uat, hotfix -> main.
#   env FREEZE (optional): environment branches in a release freeze, e.g. "main" or "uat,main";
#   only hotfixes, rollbacks and back-merges may merge into them. FREEZE_NOTE explains why.
# Exit 0 = allowed. Exit 1 = rejected, with the reason printed (used as the PR check message).
#
# Branch kinds
#   feature/<STORY>-<RELEASE>   developer work        -> qa
#   bugfix/<STORY>-<RELEASE>    developer fix         -> qa or uat
#   hotfix/<STORY>-<RELEASE>    production fix        -> main (back-merged main -> uat -> qa)
#   promote/<STORY>-<RELEASE>   one story, cherry-picked from the environment below -> uat or main
#   release/<RELEASE>           everything in the environment below, as one release -> uat or main
#   revert/PR-<number>          rollback of a merged PR -> the environment that PR went to
#   backmerge/<from>-into-<to>-<sha>  back-merge with conflicts resolved -> qa or uat
set -uo pipefail
NAME_ONLY=false
if [[ "${1:-}" == "--name" ]]; then NAME_ONLY=true; shift; fi
HEAD="$1"; BASE="${2:-}"; EXPECTED="${EXPECTED_TARGET:-}"

STORY='[A-Z][A-Z0-9]*-[0-9]+'; REL='R[0-9]+(\.[0-9]+)*'
RE_WORK="^(feature|bugfix|hotfix|promote)/${STORY}-${REL}\$"
RE_RELEASE="^release/${REL}\$"
RE_REVERT='^revert/PR-[0-9]+$'
RE_BACK='^backmerge/(uat-into-qa|main-into-uat)-[0-9a-f]{7,40}$'

fail_name() {
  echo "Branch name '$HEAD' fails the naming convention."
  echo "Use <type>/<STORY>-<RELEASE>: type feature|bugfix|hotfix, story number in capitals like ABSC-2345,"
  echo "release like R1, R1.1 or R24.3. Example: feature/ABSC-2345-R24.3"
  exit 1
}

case "$HEAD" in qa|uat|main) KIND=env;; release/*) KIND=release;; revert/*) KIND=revert;; backmerge/*) KIND=backmerge;; *) KIND=work;; esac
case "$KIND" in
  env) ;;
  release) [[ "$HEAD" =~ $RE_RELEASE ]] || fail_name;;
  revert) [[ "$HEAD" =~ $RE_REVERT ]] || fail_name;;
  backmerge) [[ "$HEAD" =~ $RE_BACK ]] || fail_name;;
  work) [[ "$HEAD" =~ $RE_WORK ]] || fail_name;;
esac
if $NAME_ONLY; then echo "OK: $HEAD follows the naming convention"; exit 0; fi

frozen() {
  [[ ",${FREEZE:-}," == *",$BASE,"* ]] || return 0
  echo "$BASE is in a release freeze${FREEZE_NOTE:+: $FREEZE_NOTE}. Only hotfixes, rollbacks and back-merges may merge now."
  exit 1
}

# Environment-to-environment PRs (release promotion and back-merge)
case "$HEAD>$BASE" in
  "qa>uat"|"uat>main") frozen; echo "OK: release promotion $HEAD -> $BASE"; exit 0;;
  "uat>qa"|"main>uat") echo "OK: back-merge $HEAD -> $BASE"; exit 0;;
esac
case "$KIND" in
  env) echo "$HEAD may not merge into $BASE. Allowed: qa->uat, uat->main (release), main->uat, uat->qa (back-merge)."; exit 1;;
  release)
    [[ "$BASE" == uat || "$BASE" == main ]] || { echo "A release branch merges into uat or main, not '$BASE'."; exit 1; }
    [[ -z "$EXPECTED" || "$EXPECTED" == "$BASE" ]] || { echo "Release '$HEAD' was opened for '$EXPECTED', not '$BASE'."; exit 1; }
    frozen; echo "OK: release $HEAD -> $BASE"; exit 0;;
  revert)
    [[ "$BASE" =~ ^(qa|uat|main)$ ]] || { echo "A rollback merges into qa, uat or main."; exit 1; }
    [[ -z "$EXPECTED" || "$EXPECTED" == "$BASE" ]] || { echo "Rollback '$HEAD' belongs to '$EXPECTED', not '$BASE'."; exit 1; }
    echo "OK: rollback $HEAD -> $BASE"; exit 0;;
  backmerge)
    TO="${HEAD#backmerge/}"; TO="${TO#*-into-}"; TO="${TO%%-*}"
    [[ "$BASE" == "$TO" ]] || { echo "Back-merge branch '$HEAD' merges into '$TO', not '$BASE'."; exit 1; }
    echo "OK: back-merge $HEAD -> $BASE"; exit 0;;
esac

[[ "$HEAD" =~ $RE_WORK ]]
TYPE="${BASH_REMATCH[1]}"
case "$TYPE" in
  feature) ALLOWED="qa";;
  bugfix)  ALLOWED="qa uat";;
  hotfix)  ALLOWED="main";;
  promote) ALLOWED="uat main";;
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
[[ "$TYPE" == hotfix ]] || frozen
echo "OK: $HEAD -> $BASE"
