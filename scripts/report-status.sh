#!/usr/bin/env bash
# Writes a pipeline result back to Deployment_Request__c in the DEV org (alias "dev"),
# matched by Branch_Name__c, so the Agentforce agent can report status and explain errors.
#
# Usage: report-status.sh <branch> "<status>" [error-file] [extra field=value pairs...]
# Example: report-status.sh bugfix/uat/discount "PR Open" "" "PR_Number__c=12" "PR_URL__c='https://...'"
#
# Environment and back-merge branches (qa, uat, main, backmerge/...) have no request record: the script exits quietly.
set -uo pipefail

BRANCH="$1"; STATUS="$2"; ERRFILE="${3:-}"; shift $(( $# >= 3 ? 3 : $# ))
case "$BRANCH" in feature/*|bugfix/*|hotfix/*|promote/*|release/*|revert/*) ;; *) echo "No request record for $BRANCH"; exit 0;; esac

RUN_URL="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"
ERR=""
if [[ -n "$ERRFILE" && -s "$ERRFILE" ]]; then
  # remove quotes/backslashes so the value is safe inside --values, flatten, cap length
  ERR=$(tr -d "'\"\\\\" < "$ERRFILE" | tr '\r\n' '  ' | cut -c1-3000)
fi

VALUES="Status__c='${STATUS}' Last_Run_URL__c='${RUN_URL}' Error_Details__c='${ERR}'"
for kv in "$@"; do VALUES="$VALUES $kv"; done

sf data update record \
  --sobject Deployment_Request__c \
  --where "Branch_Name__c='${BRANCH}'" \
  --values "$VALUES" \
  --target-org dev || echo "::warning::Could not write status back to DEV for $BRANCH"
