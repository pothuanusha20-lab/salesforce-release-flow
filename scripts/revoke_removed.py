#!/usr/bin/env python3
"""Access removed in Git is removed in the org too.

A profile deploy only changes the entries the file contains, so an entry that disappears from a profile (a rollback,
a merge that kept the other side, lines deleted on purpose) would leave the access in place in the org. Before a
deploy or a check-only deploy, every access entry that was in <from-ref> and is gone now is written back with no
access (false / Hidden / None). Permission sets get the same treatment so the result never depends on deploy
semantics. Entries for components that this deploy deletes are skipped (they go with the component).

Usage (CI working tree, after the delta was built):
  revoke_removed.py --from <ref> [--destructive changed/destructiveChanges/destructiveChanges.xml] [--label QA]
  revoke_removed.py test
"""
import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sf_merge  # noqa: E402
from profile_clean import REF  # noqa: E402

# tags whose entry can say "no access"; layout assignments, IP ranges etc. have no such state
NO_ACCESS = {
    "fieldPermissions", "objectPermissions", "classAccesses", "pageAccesses", "applicationVisibilities",
    "recordTypeVisibilities", "customPermissions", "flowAccesses", "userPermissions", "customMetadataTypeAccesses",
    "customSettingAccesses", "agentAccesses", "tabVisibilities", "tabSettings",
}


def no_access(raw, tag, is_profile):
    out = re.sub(r"<(\w+)>true</\1>", r"<\1>false</\1>", raw)
    if tag == "tabVisibilities":
        out = re.sub(r"<visibility>[^<]*</visibility>", "<visibility>Hidden</visibility>", out)
    if tag == "tabSettings":
        out = re.sub(r"<visibility>[^<]*</visibility>", "<visibility>None</visibility>", out)
    return out


def deleted_members(path):
    """{'CustomField:Account.X__c', ...} from a destructiveChanges.xml"""
    if not path or not os.path.isfile(path):
        return set()
    text = open(path, encoding="utf-8").read()
    out = set()
    for block in re.findall(r"<types>(.*?)</types>", text, re.S):
        name = re.search(r"<name>([^<]+)</name>", block)
        for m in re.findall(r"<members>([^<]+)</members>", block):
            out.add(f"{name.group(1) if name else ''}:{m}")
    return out


def revoke_text(before, after, path, deleted=frozenset()):
    """-> (new_after_text, [names given no access])"""
    is_profile = path.endswith(".profile-meta.xml")
    _, bi, _ = sf_merge.split_xml(before)
    ah, ai, at = sf_merge.split_xml(after)
    have = {it[0] for it in ai}
    result = list(ai)
    names = []
    for idx, (key, raw, canon, tag, fields) in enumerate(bi):
        if key in have or tag not in NO_ACCESS:
            continue
        mtype, fld = REF.get(tag, ("", ""))
        name = fields.get(fld) or fields.get("name") or key.partition(":")[2]
        if mtype and f"{mtype}:{name}" in deleted:
            continue
        if tag == "fieldPermissions" and f"CustomObject:{name.split('.')[0]}" in deleted:
            continue
        entry = (key, no_access(raw, tag, is_profile), "", tag, fields)
        # keep the schema order: right after the nearest earlier entry of the old file that is still there
        pos = 0
        keys_now = [it[0] for it in result]
        for prev in reversed(bi[:idx]):
            if prev[0] in keys_now:
                pos = keys_now.index(prev[0]) + 1
                break
        result.insert(pos, entry)
        names.append(name)
    if not names:
        return after, []
    return ah + "".join(it[1] for it in result) + at, names


def git_show(ref, path):
    r = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def main():
    if sys.argv[1:] == ["test"]:
        return selftest()
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="ref", required=True)
    ap.add_argument("--destructive", default="changed/destructiveChanges/destructiveChanges.xml")
    ap.add_argument("--label", default="the org")
    a = ap.parse_args()
    deleted = deleted_members(a.destructive)
    files = subprocess.run(["git", "diff", "--name-only", a.ref, "HEAD", "--", "force-app"],
                           capture_output=True, text=True).stdout.split("\n")
    for path in files:
        if not path.endswith((".profile-meta.xml", ".permissionset-meta.xml")) or not os.path.isfile(path):
            continue
        before = git_show(a.ref, path)
        if not before:
            continue
        after = open(path, encoding="utf-8").read()
        new, names = revoke_text(before, after, path, deleted)
        if names:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(new)
            who = sf_merge.top_label(after) or sf_merge.display_name(path)
            print(f"{who}: access to {', '.join(names)} was removed in Git, so it is set to no access in {a.label}")


def selftest():
    before = ('<?xml version="1.0" encoding="UTF-8"?>\n<PermissionSet xmlns="http://soap.sforce.com/2006/04/metadata">\n'
              '    <description>d</description>\n'
              '    <fieldPermissions>\n        <editable>false</editable>\n        <field>Account.Rating</field>\n'
              '        <readable>true</readable>\n    </fieldPermissions>\n'
              '    <hasActivationRequired>false</hasActivationRequired>\n    <label>Sales Rep</label>\n'
              '    <objectPermissions>\n        <allowCreate>false</allowCreate>\n        <allowRead>true</allowRead>\n'
              '        <object>Account</object>\n    </objectPermissions>\n'
              '    <tabSettings>\n        <tab>standard-Account</tab>\n        <visibility>Visible</visibility>\n'
              '    </tabSettings>\n</PermissionSet>\n')
    after = ('<?xml version="1.0" encoding="UTF-8"?>\n<PermissionSet xmlns="http://soap.sforce.com/2006/04/metadata">\n'
             '    <description>d</description>\n    <hasActivationRequired>false</hasActivationRequired>\n'
             '    <label>Sales Rep</label>\n</PermissionSet>\n')
    new, names = revoke_text(before, after, "x/Sales_Rep.permissionset-meta.xml")
    assert names == ["Account.Rating", "Account", "standard-Account"], names
    assert new.index("<fieldPermissions>") < new.index("<hasActivationRequired>") < new.index("<objectPermissions>")
    assert "<readable>false</readable>" in new and "<allowRead>false</allowRead>" in new and "<visibility>None<" in new
    assert "true" not in new.split("<fieldPermissions>")[1]
    same, none = revoke_text(before, before, "x/Sales_Rep.permissionset-meta.xml")
    assert same == before and none == []
    skip, n2 = revoke_text(before, after, "x/Sales_Rep.permissionset-meta.xml", {"CustomObject:Account"})
    assert "Account.Rating" not in n2 and "Account" not in n2, n2
    print("revoke_removed self-test passed")


if __name__ == "__main__":
    main()
