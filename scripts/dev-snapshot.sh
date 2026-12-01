#!/usr/bin/env bash
# Retrieves components from the DEV org (alias "dev") into a separate folder, so they can be compared
# with a branch without touching the working tree.
# Usage: dev-snapshot.sh <folder> [--members "Type:Name,..."] [--manifest-from-ref origin/<branch>] [--target-ref origin/<branch>]
#
# Profiles: a profile retrieved on its own only contains user permissions. It is retrieved together with the
# objects it covers (custom objects, the objects named in the branch version, the objects whose access changed
# in DEV in the last 30 days), plus classes, pages, tabs, apps and custom permissions. The result is laid over
# the branch version key by key (scripts/sf_merge.py overlay), so access the retrieve did not cover is kept
# instead of showing up as a false removal. Custom labels are laid over the same way (one file holds them all).
set -euo pipefail
SNAP="$1"; shift
MEMBERS=""; REF=""; TREF=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --members) MEMBERS="$2"; shift 2;;
    --manifest-from-ref) REF="$2"; shift 2;;
    --target-ref) TREF="$2"; shift 2;;
    *) echo "unknown option $1"; exit 1;;
  esac
done
HERE="$(cd "$(dirname "$0")" && pwd)"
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

PROFILES=(); ARGS=()
if [[ -n "$MEMBERS" ]]; then
  IFS=',' read -ra ITEMS <<< "$MEMBERS"
  for m in "${ITEMS[@]}"; do
    case "$m" in
      Profile:*) PROFILES+=("${m#Profile:}");;
      *) ARGS+=(--metadata "$m");;
    esac
  done
fi
if [[ ${#ARGS[@]} -gt 0 ]]; then
  (cd "$SNAP" && sf project retrieve start "${ARGS[@]}" --target-org dev --json > retrieve-members.json) \
    || { echo "Retrieve from DEV failed: $(jq -r '.message // empty' "$SNAP/retrieve-members.json")"; exit 1; }
fi

for P in "${PROFILES[@]+"${PROFILES[@]}"}"; do
  W=$(mktemp -d); cp sfdx-project.json "$W/"; mkdir -p "$W/force-app/main/default"
  REL="force-app/main/default/profiles/$P.profile-meta.xml"
  BRANCH_VERSION=""
  [[ -n "$TREF" ]] && BRANCH_VERSION=$(git show "$TREF:$REL" 2>/dev/null || true)
  SINCE=$(date -u -d '30 days ago' +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v-30d +%Y-%m-%dT%H:%M:%SZ)
  PQ=${P//\'/\\\'}
  OBJS=$( {
    for T in FieldPermissions ObjectPermissions; do
      sf data query -o dev --json -q "SELECT SobjectType FROM $T WHERE Parent.Profile.Name = '$PQ' AND SystemModstamp > $SINCE GROUP BY SobjectType" 2>/dev/null \
        | jq -r '.result.records[]?.SobjectType // empty' || true
    done
    printf '%s' "$BRANCH_VERSION" | { grep -oE '<(object|field)>[A-Za-z0-9_]+' || true; } | sed -E 's/<(object|field)>//' | sed 's/\..*//'
  } | sort -u ) || true
  python3 - "$W/package.xml" "$P" $OBJS <<'EOF'
import sys
out, prof, objs = sys.argv[1], sys.argv[2], sys.argv[3:]
types = {"Profile": [prof], "CustomObject": ["*"] + sorted(set(objs)), "ApexClass": ["*"], "ApexPage": ["*"],
         "CustomTab": ["*"], "CustomApplication": ["*"], "CustomPermission": ["*"], "Flow": ["*"]}
from xml.sax.saxutils import escape
body = "".join("    <types>\n" + "".join(f"        <members>{escape(m)}</members>\n" for m in ms)
               + f"        <name>{t}</name>\n    </types>\n" for t, ms in types.items())
open(out, "w").write('<?xml version="1.0" encoding="UTF-8"?>\n<Package xmlns="http://soap.sforce.com/2006/04/metadata">\n'
                     + body + "    <version>62.0</version>\n</Package>\n")
EOF
  (cd "$W" && sf project retrieve start --manifest package.xml --target-org dev --json > retrieve-profile.json) \
    || { echo "Retrieve of profile $P from DEV failed: $(jq -r '.message // empty' "$W/retrieve-profile.json")"; exit 1; }
  [[ -f "$W/$REL" ]] || { echo "Profile $P was not returned by DEV"; exit 1; }
  mkdir -p "$SNAP/force-app/main/default/profiles"
  if [[ -n "$BRANCH_VERSION" ]]; then
    printf '%s\n' "$BRANCH_VERSION" > "$W/branch.xml"
    python3 "$HERE/sf_merge.py" overlay "$W/branch.xml" "$W/$REL" > "$SNAP/$REL"
  else
    cp "$W/$REL" "$SNAP/$REL"
  fi
  echo "Profile $P retrieved with $(echo "$OBJS" | grep -c . || true) related object(s) plus all custom objects"
done

# custom labels: one file holds them all; lay the retrieved ones over the branch version
LAB="force-app/main/default/labels/CustomLabels.labels-meta.xml"
if [[ -n "$TREF" && -f "$SNAP/$LAB" ]] && git show "$TREF:$LAB" > "$SNAP/branch-labels.xml" 2>/dev/null; then
  python3 "$HERE/sf_merge.py" overlay "$SNAP/branch-labels.xml" "$SNAP/$LAB" > "$SNAP/labels.tmp" && mv "$SNAP/labels.tmp" "$SNAP/$LAB"
fi
rm -f "$SNAP/branch-labels.xml"
echo "DEV snapshot: $(find "$SNAP/force-app" -type f | wc -l | tr -d ' ') file(s)"
