#!/usr/bin/env python3
"""Deleting components through Git (retrieve-commit.yml mode=delete).
Usage: delete_paths.py "<names>" <out-file>
  names: comma-separated, as the developer said them: Type:Name, Object.Field__c, Field__c, "Account Layout", ...
Writes the files to `git rm` to <out-file>. Access to a deleted field or object is removed from permission sets and
profiles in the same commit (otherwise their deploy fails). Anything else that still uses a deleted field or
object (layouts, flows, pages, Apex, agents) stops the delete with a plain message: remove the use first.
Merging the PR deploys the deletion as a destructive change (sfdx-git-delta writes destructiveChanges.xml)."""
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from da_diff import member_of  # noqa: E402

ROOT = "force-app/main/default/"


def tracked():
    return [p for p in subprocess.run(["git", "ls-files", "force-app"], capture_output=True, text=True).stdout.split("\n") if p]


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def matches(name, member):
    full, mtype, short = member
    n = norm(name)
    if ":" in name:
        return norm(full) == n
    return n in (norm(short), norm(full.split(":", 1)[1]), norm(short.replace("__c", "")))


def main():
    names = [n.strip() for n in sys.argv[1].split(",") if n.strip()]
    out = sys.argv[2]
    files = tracked()
    by_member = {}
    for p in files:
        m = member_of(p)
        by_member.setdefault(m, []).append(p)
    errors, paths, deleted = [], [], []
    for name in names:
        hits = [m for m in by_member if matches(name, m)]
        if not hits:
            errors.append(f"{name} isn't in this branch, so there is nothing to delete.")
            continue
        if len(hits) > 1:
            errors.append(f"'{name}' matches {', '.join(h[0] for h in hits)}. Say which one.")
            continue
        m = hits[0]
        found = list(by_member[m])
        if m[1] == "CustomObject":
            obj = m[2]
            found = [p for p in files if p.startswith(f"{ROOT}objects/{obj}/")]
        paths += found
        deleted.append(m)
    gone = set(paths)
    # who still uses a deleted field or object?
    refs = []
    for full, mtype, short in deleted:
        if mtype == "CustomField":
            obj, fld = full.split(":", 1)[1].split(".", 1)
            refs.append((f"{obj}.{fld}", obj, fld))
        elif mtype == "CustomObject":
            refs.append((short, short, None))
    notes = []
    for p in files:
        if p in gone or not os.path.exists(p):
            continue
        try:
            text = open(p, encoding="utf-8").read()
        except UnicodeDecodeError:
            continue
        new = text
        for qual, obj, fld in refs:
            used = qual in text or (fld and f"/layouts/{obj}-" in p and f"<field>{fld}</field>" in text)
            if not used:
                continue
            if "/permissionsets/" in p or "/profiles/" in p:
                if fld:
                    new = re.sub(rf"[ \t]*<fieldPermissions>(?:(?!</fieldPermissions>).)*<field>{re.escape(qual)}</field>"
                                 rf"(?:(?!</fieldPermissions>).)*</fieldPermissions>\n?", "", new, flags=re.S)
                else:
                    new = re.sub(rf"[ \t]*<(objectPermissions|fieldPermissions)>(?:(?!</\1>).)*<(object|field)>"
                                 rf"{re.escape(obj)}(\.[A-Za-z0-9_]+)?</\2>(?:(?!</\1>).)*</\1>\n?", "", new, flags=re.S)
            else:
                who = member_of(p)
                errors.append(f"{qual} is still used by {who[2]} ({who[1]}). Remove it there in DEV and commit that "
                              f"first, then delete {qual}.")
        if new != text:
            open(p, "w", encoding="utf-8").write(new)
            notes.append(f"removed access to {', '.join(r[0] for r in refs)} from {member_of(p)[2]}")
    if errors:
        print("\n".join(dict.fromkeys(errors)))
        sys.exit(1)
    with open(out, "w") as fh:
        fh.write("\n".join(paths) + "\n")
    for n in notes:
        print(n, file=sys.stderr)
    print(f"Deleting {', '.join(d[0] for d in deleted)} ({len(paths)} file(s))")


if __name__ == "__main__":
    main()
