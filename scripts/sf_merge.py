#!/usr/bin/env python3
"""Salesforce-aware three-way merge for the Deployment Assistant.

Profiles and permission sets merge by key, not by line: every permission is keyed by its field, object,
class, tab, ... so two people changing different permissions in the same file is not a conflict.
Agent Script (.agent) files merge by top-level block (each topic / subagent / variables block).
Only when both sides changed the same key differently is there a real clash; it is answered with
"mine" (the work branch) or "theirs" (the environment branch).

  driver <base> <ours> <theirs> <path>    git merge driver: writes the result into <ours>; exit 1 on an open clash
  overlay <target-file> <retrieved-file>  prints the retrieved profile laid over the branch version (keys the
                                          retrieve did not cover are kept, so nothing is removed by accident)
  plan --base REF --ours REF --theirs REF [--answers A]   classifies the files both sides changed (JSON)
  test                                    self-test

Environment for driver/plan: DA_ANSWERS="id=mine;id=theirs", DA_CLASHES=<jsonl file to append open clashes>,
DA_LOG=<jsonl file for merge notes>, DA_OURS_LABEL (default "your branch"), DA_THEIRS_LABEL (default "the target").
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

KEYS = {
    "applicationVisibilities": ["application"], "classAccesses": ["apexClass"],
    "customMetadataTypeAccesses": ["name"], "customPermissions": ["name"], "customSettingAccesses": ["name"],
    "externalDataSourceAccesses": ["externalDataSource"], "fieldPermissions": ["field"], "flowAccesses": ["flow"],
    "layoutAssignments": ["layout", "recordType"], "objectPermissions": ["object"], "pageAccesses": ["apexPage"],
    "recordTypeVisibilities": ["recordType"], "tabVisibilities": ["tab"], "tabSettings": ["tab"],
    "userPermissions": ["name"], "agentAccesses": ["agentName"],
    "externalCredentialPrincipalAccesses": ["externalCredentialPrincipal"],
    "emailRoutingAddressAccesses": ["emailRoutingAddress"], "servicePresenceStatusAccesses": ["servicePresenceStatus"],
    "categoryGroupVisibilities": ["dataCategoryGroup"], "loginIpRanges": ["startAddress", "endAddress"],
    "customSettingAccess": ["name"], "permissionSetGroupComponents": ["permissionSet"], "labels": ["fullName"],
}
WHAT = {
    "fieldPermissions": "access to {}", "objectPermissions": "access to object {}", "classAccesses": "access to class {}",
    "pageAccesses": "access to page {}", "tabVisibilities": "tab {}", "tabSettings": "tab {}",
    "userPermissions": "permission {}", "applicationVisibilities": "app {}", "recordTypeVisibilities": "record type {}",
    "layoutAssignments": "layout assignment {}", "flowAccesses": "access to flow {}",
    "customPermissions": "custom permission {}", "agentAccesses": "access to agent {}", "labels": "label {}",
}
NS = "http://soap.sforce.com/2006/04/metadata"


def keyed_kind(path):
    if path.endswith(".profile-meta.xml"):
        return "Profile"
    if path.endswith(".permissionset-meta.xml"):
        return "PermissionSet"
    if path.endswith(".agent"):
        return "Agent"
    if path.endswith(".labels-meta.xml"):
        return "CustomLabels"
    return None


def display_name(path):
    base = os.path.basename(path)
    for suf in (".profile-meta.xml", ".permissionset-meta.xml", ".agent", ".labels-meta.xml"):
        if base.endswith(suf):
            return base[: -len(suf)]
    return base


def clash_id(path, key):
    return hashlib.sha1(f"{path}|{key}".encode()).hexdigest()[:8]


# ------------------------------------------------------------------ XML (profiles and permission sets)
def split_xml(text):
    """-> (head, [(key, raw, canon, tag, fields)], tail). Raw chunks keep their exact formatting."""
    lines = text.splitlines(keepends=True)
    head, items, tail = [], [], []
    i = 0
    while i < len(lines) and not re.match(r"^\s*<(Profile|PermissionSet|PermissionSetGroup|CustomLabels)\b", lines[i]):
        head.append(lines[i])
        i += 1
    if i < len(lines):
        head.append(lines[i])
        i += 1
    root_close = re.compile(r"^\s*</(Profile|PermissionSet|PermissionSetGroup|CustomLabels)>")
    while i < len(lines):
        ln = lines[i]
        if root_close.match(ln):
            tail = lines[i:]
            break
        m = re.match(r"^(\s*)<([A-Za-z]+)(\s[^>]*)?>", ln)
        if not m:
            i += 1
            continue
        tag = m.group(2)
        chunk = [ln]
        if not re.search(rf"</{tag}>\s*$", ln) and not ln.rstrip().endswith("/>"):
            i += 1
            while i < len(lines):
                chunk.append(lines[i])
                if re.match(rf"^\s*</{tag}>", lines[i]):
                    break
                i += 1
        i += 1
        raw = "".join(chunk)
        try:
            el = ET.fromstring(raw.strip())
        except ET.ParseError:
            el = None
        fields = {}
        if el is not None and len(el):
            for c in el:
                fields[c.tag] = (c.text or "").strip()
            canon = tag + "{" + ";".join(f"{c.tag}={(c.text or '').strip()}" for c in el) + "}"
            ids = KEYS.get(tag)
            key = tag + ":" + "|".join(fields.get(k, "") for k in ids) if ids else canon
        else:
            canon = re.sub(r"\s+", "", raw)
            key = tag  # scalar such as <custom>, <label>, <userLicense>
        items.append((key, raw, canon, tag, fields))
    return "".join(head), items, "".join(tail)


KIND_WORDS = {"Profile": "profile", "PermissionSet": "permission set", "CustomLabels": "custom labels"}


def top_label(text):
    """The label people see (permission sets have one; profiles are named by their label already)."""
    m = re.search(r"^ {4}<label>([^<]+)</label>", text or "", re.M)
    return m.group(1).strip() if m else ""


def describe_xml(path, key, o, t, ours_label, theirs_label, who=None):
    tag, _, ident = key.partition(":")
    what = WHAT.get(tag, tag + " {}").format(ident or tag)
    who = who or display_name(path)
    kind = KIND_WORDS.get(keyed_kind(path), "file")
    if o is None:
        return f"Your branch removed {who}'s {what}, and {theirs_label} changed it. Keep yours (removed) or {theirs_label}'s?"
    if t is None:
        return f"{theirs_label} removed {who}'s {what}, and your branch changed it. Keep yours or {theirs_label}'s (removed)?"
    diffs = [k for k in o[4] if o[4].get(k) != t[4].get(k)] or list(o[4])
    mine = ", ".join(f"{k} = {o[4].get(k, '')}" for k in diffs) or "your value"
    theirs = ", ".join(f"{k} = {t[4].get(k, '')}" for k in diffs) or f"{theirs_label}'s value"
    return (f"Your branch and {theirs_label} both changed {who}'s {what} ({kind}). You set {mine}; "
            f"{theirs_label} has {theirs}. Keep yours or {theirs_label}'s?")


# ------------------------------------------------------------------ Agent Script (.agent)
def split_agent(text):
    """Top-level blocks: a line at column 0 (not a comment) starts a block; comments above attach to it."""
    lines = text.splitlines(keepends=True)
    items, cur, key, pending = [], [], None, []
    for ln in lines:
        top = ln[:1] not in (" ", "\t", "\n", "\r", "#", "") and ln.strip()
        if top:
            if key is not None:
                items.append((key, "".join(cur)))
            key, cur = ln.strip(), pending + [ln]
            pending = []
        elif key is None or (ln.startswith("#") and not cur[-1].strip()):
            pending.append(ln)
        else:
            cur.append(ln)
    if key is not None:
        items.append((key, "".join(cur + pending)))
        pending = []
    head = "".join(pending)
    return head, [(k, raw, raw.strip(), k.split()[0], {}) for k, raw in items], ""


def describe_agent(path, key, o, t, ours_label, theirs_label):
    who = display_name(path)
    block = key.rstrip(":")
    kind, _, name = block.partition(" ")
    label = f"topic {name}" if kind in ("subagent", "topic", "start_agent") else f"the {block} block"
    if o is None or t is None:
        side = "Your branch" if o is None else theirs_label
        return f"{side} removed {label} of agent {who}, and the other side changed it. Keep yours or {theirs_label}'s?"
    no, nt = len(o[1].splitlines()), len(t[1].splitlines())
    return (f"Your branch and {theirs_label} both changed {label} of agent {who} (yours is {no} lines, "
            f"{theirs_label}'s is {nt}). I keep one whole version so the agent stays valid. Keep yours or {theirs_label}'s?")


# ------------------------------------------------------------------ the merge
def merge_text(path, base, ours, theirs, answers, ours_label="your branch", theirs_label="the target", default=None):
    """-> (merged_text, open_clashes[list of dict], notes[list of str])"""
    kind = keyed_kind(path)
    split = split_agent if kind == "Agent" else split_xml
    who = top_label(ours) or top_label(theirs) or display_name(path)
    describe = describe_agent if kind == "Agent" else (lambda *a: describe_xml(*a, who=who))
    bh, bi, _ = split(base or "")
    oh, oi, ot = split(ours or "")
    th, ti, tt = split(theirs or "")
    B = {k: it for k, *rest in bi for it in [(k, *rest)]}
    O = {it[0]: it for it in oi}
    T = {it[0]: it for it in ti}
    chosen, clashes, notes = {}, [], {"theirs": 0, "ours": 0, "answered": 0, "default": 0}
    defaulted = []
    for k in list(dict.fromkeys([i[0] for i in oi] + [i[0] for i in ti] + [i[0] for i in bi])):
        b, o, t = B.get(k), O.get(k), T.get(k)
        cb, co, ct = (x[2] if x else None for x in (b, o, t))
        if co == ct:
            chosen[k] = o
        elif co == cb:
            chosen[k] = t
            notes["theirs"] += 1
        elif ct == cb:
            chosen[k] = o
            notes["ours"] += 1
        else:
            cid = clash_id(path, k)
            ans = answers.get(cid) or default
            if ans in ("mine", "theirs"):
                chosen[k] = o if ans == "mine" else t
                notes["answered" if answers.get(cid) else "default"] += 1
                if not answers.get(cid):
                    tag, _, ident = k.partition(":")
                    defaulted.append(WHAT.get(tag, tag + " {}").format(ident or tag) if kind != "Agent" else k)
            else:
                chosen[k] = o
                clashes.append({"id": cid, "path": path, "key": k,
                                "question": describe(path, k, o, t, ours_label, theirs_label)})
    # ours order first; keys only on the theirs side go right after their nearest preceding key
    order = [i[0] for i in oi]
    for idx, it in enumerate(ti):
        if it[0] in order:
            continue
        prev = next((ti[j][0] for j in range(idx - 1, -1, -1) if ti[j][0] in order), None)
        order.insert(order.index(prev) + 1 if prev else 0, it[0])
    body = "".join(chosen[k][1] for k in order if chosen.get(k) is not None)
    if kind == "Agent":
        merged = (oh or th) + body
    else:
        merged = (oh or th) + body + (ot or tt)
    note = []
    if notes["theirs"]:
        note.append(f"{notes['theirs']} change(s) from {theirs_label}")
    if notes["ours"]:
        note.append(f"{notes['ours']} of yours" if ours_label == "your branch" else f"{notes['ours']} of {ours_label}'s")
    if notes["answered"]:
        note.append(f"{notes['answered']} clash(es) as you chose")
    if notes["default"]:
        note.append(f"{notes['default']} clash(es) with {theirs_label if default == 'theirs' else ours_label}'s version"
                    f" ({'; '.join(defaulted)})")
    return merged, clashes, (f"{who}: kept " + ", ".join(note)) if note else ""


def parse_answers(s):
    out = {}
    for part in (s or "").replace(",", ";").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip().lower()
    return out


def _append(envname, obj):
    p = os.environ.get(envname)
    if p:
        with open(p, "a") as fh:
            fh.write(json.dumps(obj) + "\n")


def read(p):
    try:
        with open(p, encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return ""


def cmd_driver(base, ours, theirs, path):
    merged, clashes, note = merge_text(path, read(base), read(ours), read(theirs),
                                       parse_answers(os.environ.get("DA_ANSWERS")),
                                       os.environ.get("DA_OURS_LABEL", "your branch"),
                                       os.environ.get("DA_THEIRS_LABEL", "the target"),
                                       os.environ.get("DA_DEFAULT") or None)
    with open(ours, "w", encoding="utf-8") as fh:
        fh.write(merged)
    for c in clashes:
        _append("DA_CLASHES", c)
    if note:
        _append("DA_LOG", {"path": path, "note": note})
    return 1 if clashes else 0


def cmd_overlay(target_file, retrieved_file):
    """Branch version + every key the retrieve returned (retrieved wins). Keys the retrieve did not cover stay."""
    tgt, ret = read(target_file), read(retrieved_file)
    if not tgt.strip():
        sys.stdout.write(ret)
        return 0
    h, ti, tail = split_xml(tgt)
    _, ri, _ = split_xml(ret)
    R = {i[0]: i for i in ri}
    order = [i[0] for i in ti]
    for idx, it in enumerate(ri):
        if it[0] in order:
            continue
        prev = next((ri[j][0] for j in range(idx - 1, -1, -1) if ri[j][0] in order), None)
        order.insert(order.index(prev) + 1 if prev else 0, it[0])
    T = {i[0]: i for i in ti}
    sys.stdout.write(h + "".join((R.get(k) or T.get(k))[1] for k in order) + tail)
    return 0


def git_show(ref, path):
    r = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True)
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None


def cmd_plan(base, ours, theirs, answers):
    """Which files both sides changed, and what a merge would need. Prints JSON:
    {"files": [...], "auto": [notes], "clashes": [{id, path, question}], "textual": [paths git can't merge]}"""
    mb = subprocess.run(["git", "merge-base", ours, theirs], capture_output=True, text=True).stdout.strip() or base
    def changed(a, b):
        return set(subprocess.run(["git", "diff", "--name-only", a, b, "--", "force-app"],
                                  capture_output=True, text=True).stdout.split())
    both = sorted(changed(mb, ours) & changed(mb, theirs))
    ans = parse_answers(answers)
    out = {"files": both, "auto": [], "clashes": [], "textual": []}
    ol, tl = os.environ.get("DA_OURS_LABEL", "your branch"), os.environ.get("DA_THEIRS_LABEL", "the target")
    for p in both:
        b, o, t = git_show(mb, p), git_show(ours, p), git_show(theirs, p)
        if o == t:
            continue
        if keyed_kind(p) and o is not None and t is not None:
            _, clashes, note = merge_text(p, b or "", o, t, ans, ol, tl)
            out["clashes"] += clashes
            if note:
                out["auto"].append(note)
            continue
        # anything else: does a plain three-way line merge work?
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            fs = []
            for name, content in (("b", b), ("o", o), ("t", t)):
                fp = os.path.join(d, name)
                with open(fp, "w", encoding="utf-8") as fh:
                    fh.write(content or "")
                fs.append(fp)
            r = subprocess.run(["git", "merge-file", "-p", fs[1], fs[0], fs[2]], capture_output=True)
        if r.returncode != 0 or o is None or t is None:
            cid = clash_id(p, "file")
            if ans.get(cid) in ("mine", "theirs"):
                out["auto"].append(f"{display_name(p)}: kept {'your' if ans[cid] == 'mine' else tl + chr(39) + 's'} version as you chose")
                continue
            from_member = member_label(p)
            out["textual"].append(p)
            out["clashes"].append({"id": cid, "path": p, "key": "file",
                                   "question": f"Your branch and {tl} both changed the same lines of {from_member}. "
                                               f"Keep your version of that file or {tl}'s?"})
    print(json.dumps(out))
    return 0


TYPE_WORDS = {"PermissionSet": "permission set", "Profile": "profile", "CustomLabels": "custom labels",
              "AiAuthoringBundle": "agent", "ApexClass": "Apex class", "CustomField": "field", "CustomObject": "object",
              "Layout": "layout", "Flow": "flow", "LightningComponentBundle": "Lightning component",
              "PermissionSetGroup": "permission set group", "FlexiPage": "Lightning page"}


def member_label(path):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        from da_diff import member_of
        m = member_of(path)
        name = m[2]
        if os.path.isfile(path):
            name = top_label(open(path, encoding="utf-8", errors="replace").read()) or name
        return f"{name} ({TYPE_WORDS.get(m[1], m[1])})"
    except Exception:  # noqa: BLE001
        return os.path.basename(path)


# ------------------------------------------------------------------ self-test
def _p(fields):
    body = ""
    for tag, kv in fields:
        if isinstance(kv, str):
            body += f"    <{tag}>{kv}</{tag}>\n"
        else:
            body += f"    <{tag}>\n" + "".join(f"        <{k}>{v}</{k}>\n" for k, v in kv) + f"    </{tag}>\n"
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<Profile xmlns="http://soap.sforce.com/2006/04/metadata">\n'
            + body + "</Profile>\n")


def cmd_test():
    fp = lambda f, e, r: ("fieldPermissions", [("editable", e), ("field", f), ("readable", r)])  # noqa: E731
    base = _p([("custom", "true"), fp("Account.A__c", "false", "false"), fp("Account.B__c", "false", "true"),
               ("userLicense", "Salesforce")])
    ours = _p([("custom", "true"), fp("Account.A__c", "true", "true"), fp("Account.B__c", "false", "true"),
               fp("Account.C__c", "false", "true"), ("userLicense", "Salesforce")])
    theirs = _p([("custom", "true"), fp("Account.A__c", "false", "true"), fp("Account.B__c", "true", "true"),
                 ("userLicense", "Salesforce")])
    path = "force-app/main/default/profiles/DA Test Admin.profile-meta.xml"
    merged, clashes, note = merge_text(path, base, ours, theirs, {}, "your branch", "qa")
    assert len(clashes) == 1 and clashes[0]["key"] == "fieldPermissions:Account.A__c", clashes
    assert "editable = true" in clashes[0]["question"] and "qa has editable = false" in clashes[0]["question"]
    assert "<field>Account.C__c</field>" in merged and merged.count("<fieldPermissions>") == 3
    assert "<editable>true</editable>\n        <field>Account.B__c</field>" in merged  # qa's change kept
    m2, c2, _ = merge_text(path, base, ours, theirs, {clashes[0]["id"]: "theirs"}, "your branch", "qa")
    assert not c2 and "<editable>false</editable>\n        <field>Account.A__c</field>\n        <readable>true" in m2
    ET.fromstring(m2.encode())
    # agent: different topics from both sides are kept; same topic is a clash
    ab = "system:\n    instructions: \"x\"\n\nsubagent a:\n    label: \"A\"\n\nsubagent b:\n    label: \"B\"\n"
    ao = ab.replace('label: "A"', 'label: "A2"')
    at = ab.replace('label: "B"', 'label: "B2"') + "\nsubagent c:\n    label: \"C\"\n"
    am, ac, _ = merge_text("x/Demo.agent", ab, ao, at, {})
    assert not ac and 'label: "A2"' in am and 'label: "B2"' in am and "subagent c:" in am, am
    at2 = ab.replace('label: "A"', 'label: "A3"')
    am2, ac2, _ = merge_text("x/Demo.agent", ab, ao, at2, {})
    assert len(ac2) == 1 and "topic a" in ac2[0]["question"], ac2
    # overlay: keys the retrieve did not return stay; returned keys win
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, "a"), os.path.join(d, "b")
        open(a, "w").write(ours)
        open(b, "w").write(_p([("custom", "true"), fp("Account.A__c", "false", "true"), ("userLicense", "Salesforce")]))
        import io
        old, sys.stdout = sys.stdout, io.StringIO()
        cmd_overlay(a, b)
        out, sys.stdout = sys.stdout.getvalue(), old
    assert "Account.B__c" in out and "Account.C__c" in out and out.count("<fieldPermissions>") == 3
    assert "<editable>false</editable>\n        <field>Account.A__c</field>" in out
    print("sf_merge self-test passed")
    return 0


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    cmd = argv[0]
    if cmd == "driver":
        return cmd_driver(*argv[1:5])
    if cmd == "overlay":
        return cmd_overlay(argv[1], argv[2])
    if cmd == "plan":
        import argparse
        ap = argparse.ArgumentParser()
        ap.add_argument("--base", default="")
        ap.add_argument("--ours", required=True)
        ap.add_argument("--theirs", required=True)
        ap.add_argument("--answers", default="")
        a = ap.parse_args(argv[1:])
        return cmd_plan(a.base, a.ours, a.theirs, a.answers)
    if cmd == "test":
        return cmd_test()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
