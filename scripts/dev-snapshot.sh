#!/usr/bin/env bash
# Retrieves components from the DEV org (alias "dev") into a separate folder, so they can be compared
# with a branch without touching the working tree.
# Usage: dev-snapshot.sh <folder> [--members "Type:Name,..."] [--manifest-from-ref origin/<branch>]
set -euo pipefail
SNAP="$1"; shift
MEMBERS=""; REF=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --members) MEMBERS="$2"; shift 2;;
    --manifest-from-ref) REF="$2"; shift 2;;
    *) echo "unknown option $1"; exit 1;;
  esac
done
rm -rf "$SNAP"; mkdir -p "$SNAP/force-app/main/default"
cp sfdx-project.json "$SNAP/"; [[ -f .forceignore ]] && cp .forceignore "$SNAP/"

if [[ -n "$REF" ]]; then
  # everything the branch contains, so the compare also shows components that are identical
  W=$(mktemp -d)
  git archive "$REF" force-app sfdx-project.json | tar -x -C "$W"
  (cd "$W" && sf project generate manifest --source-dir force-app --name package --output-dir . >/dev/null)
  if grep -q "<types>" "$W/package.xml"; then
    (cd "$SNAP" && sf project retrieve start --manifest "$W/package.xml" --target-org dev --json > retrieve-branch.json) \
      || echo "::warning::Some components of $REF could not be retrieved from DEV"
  fi
fi
if [[ -n "$MEMBERS" ]]; then
  ARGS=()
  IFS=',' read -ra ITEMS <<< "$MEMBERS"
  for m in "${ITEMS[@]}"; do ARGS+=(--metadata "$m"); done
  (cd "$SNAP" && sf project retrieve start "${ARGS[@]}" --target-org dev --json > retrieve-members.json) \
    || { echo "Retrieve from DEV failed: $(jq -r '.message // empty' "$SNAP/retrieve-members.json")"; exit 1; }
fi
echo "DEV snapshot: $(find "$SNAP/force-app" -type f | wc -l | tr -d ' ') file(s)"
