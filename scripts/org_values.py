#!/usr/bin/env python3
"""Replaces per-org values before a deploy (config/org-values.json): Git keeps the DEV value, each org gets its own.
Usage: org_values.py <qa|uat|prod> [--check]   (run from the repo root; changes the working tree of the CI runner only)
--check lists files that still contain a DEV value but have no value for that org (fails)."""
import fnmatch
import json
import os
import sys

org = sys.argv[1]
check = "--check" in sys.argv
cfg_path = "config/org-values.json"
if not os.path.exists(cfg_path):
    sys.exit(0)
cfg = json.load(open(cfg_path))
problems, changed = [], []
for root, _, files in os.walk("force-app"):
    for fn in files:
        path = os.path.join(root, fn)
        rules = [v for v in cfg.get("values", []) if fnmatch.fnmatch(path, v.get("files", "*")) or
                 fnmatch.fnmatch(path, "*/" + v.get("files", "*").lstrip("*/"))]
        if not rules:
            continue
        try:
            text = open(path, encoding="utf-8").read()
        except UnicodeDecodeError:
            continue
        new = text
        for v in rules:
            dev_value = v.get("dev")
            if not dev_value or dev_value not in new:
                continue
            if not v.get(org):
                problems.append(f"{path} contains the DEV value of '{v.get('name')}' but config/org-values.json has no {org} value")
                continue
            new = new.replace(dev_value, v[org])
        if new != text:
            changed.append(path)
            if not check:
                open(path, "w", encoding="utf-8").write(new)
for p in changed:
    print(f"per-org values set for {org}: {p}")
if problems:
    print("\n".join(problems), file=sys.stderr)
    sys.exit(1)
