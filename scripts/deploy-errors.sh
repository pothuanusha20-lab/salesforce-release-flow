#!/usr/bin/env bash
# Turns `sf project deploy ... --json` output into short, readable error lines.
# Usage: deploy-errors.sh <result.json> > errors.txt
set -uo pipefail
F="$1"
jq -r '[.result.details.componentFailures] | flatten | .[]? | select(. != null) | "\(.componentType // "")/\(.fullName // ""): \(.problem // "")"' "$F" 2>/dev/null
jq -r '[.result.details.runTestResult.failures] | flatten | .[]? | select(. != null) | "Test \(.name // "").\(.methodName // ""): \(.message // "")"' "$F" 2>/dev/null
jq -r 'select(.status != 0) | .message // empty' "$F" 2>/dev/null
true
