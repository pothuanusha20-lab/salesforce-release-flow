#!/usr/bin/env python3
"""Profiles and permission sets: leave out access to components the target org doesn't have.

A profile retrieved from DEV grants access to everything in DEV (fields, objects, classes, pages, tabs, apps,
record types, layouts, flows). The Metadata API rejects the whole deploy when one of those doesn't exist in the
target org. A profile deploy only changes the entries it contains, so leaving an entry out keeps the target's
current setting for it. Entries are kept when the component is standard, is in the branch (target + this commit),
or exists in the target org.

Usage: profile_clean.py --org <alias> --label QA --paths written.txt     (run from the repo root after the commit
       files were written; prints one note per file to stderr)
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sf_merge  # noqa: E402
from da_diff import member_of  # noqa: E402

# entry tag -> (metadata type, how to read the component name)
REF = {
    "fieldPermissions": ("CustomField", "field"), "objectPermissions": ("CustomObject", "object"),
    "classAccesses": ("ApexClass", "apexClass"), "pageAccesses": ("ApexPage", "apexPage"),
    "tabVisibilities": ("CustomTab", "tab"), "tabSettings": ("CustomTab", "tab"),
    "applicationVisibilities": ("CustomApplication", "application"),
    "recordTypeVisibilities": ("RecordType", "recordType"), "layoutAssignments": ("Layout", "layout"),
    "customPermissions": ("CustomPermission", "name"), "flowAccesses": ("Flow", "flow"),
    "customMetadataTypeAccesses": ("CustomObject", "name"), "customSettingAccesses": ("CustomObject", "name"),
}


def is_custom(mtype, name):
    if not name:
        return False
    if mtype == "CustomField":
        return name.endswith("__c")
    if mtype == "CustomObject":
        return bool(re.search(r"__(c|mdt|e|x|b)$", name))
    if mtype in ("CustomTab", "CustomApplication"):
        return True  # standard tabs and apps also depend on the org's features: check them too
    if mtype == "RecordType":
        return True
    if mtype == "Layout":
        return True
    return True  # classes, pages, custom permissions, flows are always custom


_cache = {}


def in_org(org, mtype):
    if mtype not in _cache:
        r = subprocess.run(["sf", "org", "list", "metadata", "-m", mtype, "-o", org, "--json"],
                           capture_output=True, text=True)
        try:
            res = json.loads(r.stdout).get("result") or []
            res = res if isinstance(res, list) else [res]
            _cache[mtype] = {x.get("fullName", "") for x in res}
        except ValueError:
            _cache[mtype] = None  # unknown: keep everything of this type
    return _cache[mtype]


_described = {}


def object_fields(org, obj):
    """Field names of <obj> in the org (None when the object doesn't exist there)."""
    if obj not in _described:
        r = subprocess.run(["sf", "sobject", "describe", "-s", obj, "-o", org, "--json"], capture_output=True, text=True)
        try:
            res = json.loads(r.stdout)
            _described[obj] = {f["name"] for f in res["result"]["fields"]} if res.get("status") == 0 else None
        except (ValueError, KeyError, TypeError):
            _described[obj] = None
    return _described[obj]


def in_branch():
    names = set()
    for root, _, files in os.walk("force-app"):
        for fn in files:
            m = member_of(os.path.join(root, fn))
            names.add(m[0])
    return names


def dry_run_fix(org, label, paths, rounds=6):
    """Check-only deploy of just these files; strip every entry the target names as missing; repeat."""
    notes = {}
    for _ in range(rounds):
        args = ["sf", "project", "deploy", "start", "--dry-run", "-o", org, "--json", "--wait", "20"]
        for p in paths:
            args += ["--source-dir", p]
        r = subprocess.run(args, capture_output=True, text=True)
        try:
            res = json.loads(r.stdout)
        except ValueError:
            return notes
        if res.get("status") == 0 and (res.get("result") or {}).get("success", True):
            return notes
        fails = ((res.get("result") or {}).get("details") or {}).get("componentFailures") or []
        fails = fails if isinstance(fails, list) else [fails]
        missing = set()
        for f in fails:
            prob = f.get("problem", "")
            m = re.search(r"no \w+ named (\S+) found", prob) or re.search(r"[Uu]nknown user permission:?\s*(\w+)", prob) \
                or re.search(r"invalid (?:user permission|permission name)[:\s]+(\w+)", prob, re.I)
            if m:
                missing.add(m.group(1).rstrip("."))
        if not missing:
            return notes
        changed = False
        for path in paths:
            text = open(path, encoding="utf-8").read()
            head, items, tail = sf_merge.split_xml(text)
            keep = [raw for key, raw, canon, tag, fields in items if not (set(fields.values()) & missing)]
            if len(keep) != len(items):
                changed = True
                notes.setdefault(path, set()).update(missing & {v for *_, fields in items for v in fields.values()})
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(head + "".join(keep) + tail)
        if not changed:
            return notes
    return notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", required=True)
    ap.add_argument("--label", default="the target org")
    ap.add_argument("--paths", required=True)
    a = ap.parse_args()
    paths = sorted({p for p in open(a.paths).read().split("\n") if p and os.path.isfile(p)
                    and ("/profiles/" in p or "/permissionsets/" in p)})
    if not paths:
        return
    branch = in_branch()
    for path in paths:
        text = open(path, encoding="utf-8").read()
        head, items, tail = sf_merge.split_xml(text)
        kept, dropped = [], []
        for key, raw, canon, tag, fields in items:
            ref = REF.get(tag)
            if not ref:
                kept.append(raw)
                continue
            mtype, fld = ref
            name = fields.get(fld, "")
            if f"{mtype}:{name}" in branch:
                kept.append(raw)
                continue
            if tag == "fieldPermissions" and "." in name:
                obj, fname = name.split(".", 1)
                have = object_fields(a.org, obj)
                (kept if have is not None and fname in have else dropped).append(raw if have is not None and fname in have else name)
                continue
            if tag == "objectPermissions" and not is_custom(mtype, name):
                exists = object_fields(a.org, name) is not None
                (kept if exists else dropped).append(raw if exists else name)
                continue
            if not is_custom(mtype, name):
                kept.append(raw)
                continue
            org_names = in_org(a.org, mtype)
            if org_names is None or name in org_names:
                kept.append(raw)
            else:
                dropped.append(name)
        if dropped:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(head + "".join(kept) + tail)
            sample = ", ".join(dropped[:6]) + (f" and {len(dropped) - 6} more" if len(dropped) > 6 else "")
            print(f"{member_of(path)[2]}: left out access to {len(dropped)} component(s) that {a.label} doesn't have "
                  f"({sample})", file=sys.stderr)
    for path, names in dry_run_fix(a.org, a.label, paths).items():
        print(f"{member_of(path)[2]}: also left out {', '.join(sorted(names))} ({a.label} rejected them)", file=sys.stderr)


if __name__ == "__main__":
    main()
