#!/usr/bin/env bash
# Logs the Salesforce CLI in to the orgs whose auth URLs are present as env vars.
# Aliases: dev, qa, uat, prod. Secrets come from GitHub Actions secrets and are never echoed.
# POC shortcut: SFDX auth URLs. For real projects switch to JWT (sf org login jwt)
# with an External Client App and a certificate.
set -euo pipefail

login() {
  local alias="$1" url="$2" f
  f=$(mktemp)
  printf '%s' "$url" > "$f"
  sf org login sfdx-url --sfdx-url-file "$f" --alias "$alias" > /dev/null
  rm -f "$f"
  echo "Logged in to $alias"
}

[[ -n "${SF_DEV_AUTH_URL:-}"  ]] && login dev  "$SF_DEV_AUTH_URL"
[[ -n "${SF_QA_AUTH_URL:-}"   ]] && login qa   "$SF_QA_AUTH_URL"
[[ -n "${SF_UAT_AUTH_URL:-}"  ]] && login uat  "$SF_UAT_AUTH_URL"
[[ -n "${SF_PROD_AUTH_URL:-}" ]] && login prod "$SF_PROD_AUTH_URL"
true
