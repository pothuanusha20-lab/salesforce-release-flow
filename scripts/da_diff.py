#!/usr/bin/env python3
"""Line diffs for the Deployment Assistant (My Changes, Compare, line-level partial commit).

  build    compare two sides (git refs or a retrieved DEV snapshot) and write one JSON record per file
  apply    rebuild files in the working tree from the line ids the developer ticked
  validate check that files are valid XML and that every custom field they reference exists

Line ids come from ops_with_ids(); build and apply use the same function, so an id always means the
same added or removed line as long as both sides are unchanged (checked with hashes).
Usage: see the workflows (diff.yml, retrieve-commit.yml).
"""
import argparse
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT_PREFIX = "force-app/main/default/"
MAX_JSON = 120000          # Long Text Area limit is 131,072 characters
TYPE_ORDER = ["CustomObject", "CustomField", "ValidationRule", "RecordType", "ListView", "GlobalValueSet", "Layout",
              "FlexiPage", "CustomLabels", "PermissionSet", "PermissionSetGroup", "Profile", "Flow", "ApexClass",
              "ApexTrigger", "LightningComponentBundle", "CustomTab", "CustomApplication", "AiAuthoringBundle"]


# ---------------------------------------------------------------- reading the two sides
def git_lines(ref, path):
    r = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True)
    return r.stdout.decode("utf-8", "replace").splitlines(keepends=True) if r.returncode == 0 else None


def dir_lines(root, path):
    full = os.path.join(root, path)
    if not os.path.isfile(full):
        return None
    with open(full, encoding="utf-8", errors="replace") as fh:
        return fh.read().splitlines(keepends=True)


def side_reader(spec):
    kind, _, val = spec.partition(":")
    if kind == "ref":
        return lambda p: git_lines(val, p)
    if kind == "dir":
        return lambda p: dir_lines(val, p)
    if kind == "work":
        return lambda p: dir_lines(".", p)
    raise SystemExit(f"bad side {spec} (use ref:<git ref>, dir:<folder> or work:)")


def side_paths(spec):
    kind, _, val = spec.partition(":")
    if kind == "ref":
        out = subprocess.run(["git", "ls-tree", "-r", "--name-only", val, "--", "force-app"],
                             capture_output=True, text=True).stdout.split()
        return set(out)
    root = val if kind == "dir" else "."
    found = set()
    for dp, _, fns in os.walk(os.path.join(root, "force-app")):
        for fn in fns:
            found.add(os.path.relpath(os.path.join(dp, fn), root))
    return found


def digest(lines):
    return hashlib.sha1("".join(lines or []).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- the diff itself
def _score(lines):
    """Prefers windows that are whole XML elements, start with an opening tag and sit at the outer level."""
    depth, ok = 0, True
    for ln in lines:
        depth += depth_delta(ln)
        if depth < 0:
            ok = False
    first = lines[0].lstrip() if lines else ""
    indent = len(lines[0]) - len(first) if lines else 0
    return (100 if ok and depth == 0 else 0) + (10 if first.startswith("<") and not first.startswith("</") else 0) - indent


def _slide(ops, seq, lo, hi, equal_lo, equal_hi):
    """Slides a pure insert/delete window (seq[lo:hi]) up or down through identical neighbouring lines."""
    up = 0
    while equal_lo is not None and equal_lo > up and lo - 1 - up >= 0 and seq[lo - 1 - up] == seq[hi - 1 - up]:
        up += 1
    down = 0
    while equal_hi is not None and equal_hi > down and hi + down < len(seq) and seq[lo + down] == seq[hi + down]:
        down += 1
    return max(range(-up, down + 1), key=lambda s: (_score(seq[lo + s:hi + s]), -abs(s)))


def opcodes(a, b):
    ops = [list(o) for o in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()]
    for k, op in enumerate(ops):
        tag, i1, i2, j1, j2 = op
        if tag not in ("insert", "delete"):
            continue
        prev = ops[k - 1] if k > 0 and ops[k - 1][0] == "equal" else None
        nxt = ops[k + 1] if k + 1 < len(ops) and ops[k + 1][0] == "equal" else None
        plen = (prev[2] - prev[1]) if prev else None
        nlen = (nxt[2] - nxt[1]) if nxt else None
        s = _slide(ops, b, j1, j2, plen, nlen) if tag == "insert" else _slide(ops, a, i1, i2, plen, nlen)
        if s:
            op[1] += s
            op[2] += s
            op[3] += s
            op[4] += s
            if prev:
                prev[2] += s
                prev[4] += s
            if nxt:
                nxt[1] += s
                nxt[3] += s
    return ops


def ops_with_ids(a, b):
    """All rows of the diff: [type, old line, new line, id, text]; id numbers only changed rows."""
    rows, nid = [], 0
    for tag, i1, i2, j1, j2 in opcodes(a, b):
        if tag == "equal":
            for k in range(i2 - i1):
                rows.append(["c", i1 + k + 1, j1 + k + 1, None, a[i1 + k]])
            continue
        if tag in ("delete", "replace"):
            for k in range(i1, i2):
                nid += 1
                rows.append(["d", k + 1, None, nid, a[k]])
        if tag in ("insert", "replace"):
            for k in range(j1, j2):
                nid += 1
                rows.append(["a", None, k + 1, nid, b[k]])
    return rows


def hunks(rows, context=3):
    changed = [i for i, r in enumerate(rows) if r[0] != "c"]
    if not changed:
        return []
    keep = set()
    for i in changed:
        keep.update(range(max(0, i - context), min(len(rows), i + context + 1)))
    out, cur = [], []
    for i in range(len(rows)):
        if i in keep:
            cur.append(i)
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    result = []
    for idx in out:
        part = [rows[i] for i in idx]
        olds = [r[1] for r in part if r[1]]
        news = [r[2] for r in part if r[2]]
        o0 = olds[0] if olds else 0
        n0 = news[0] if news else 0
        header = f"@@ -{o0},{len(olds)} +{n0},{len(news)} @@"
        result.append({"h": header, "rows": [[r[0], r[1], r[2], r[3], r[4].rstrip("\r\n")] for r in part]})
    return result


OPEN_RE = re.compile(r"<(?![/?!])[^>]*?(?<!/)>")
CLOSE_RE = re.compile(r"</[^>]+>")
VALUE_RE = re.compile(r"<(fieldItem|field|fullName|apiName|name|identifier|label|masterLabel|value|object)>([^<]{1,80})</")
TAG_RE = re.compile(r"<([A-Za-z_][\w.-]*)")


def depth_delta(line):
    return len(OPEN_RE.findall(line)) - len(CLOSE_RE.findall(line))


def block_label(lines):
    text = "".join(lines)
    tag = TAG_RE.search(text)
    tag = tag.group(1) if tag else "lines"
    val = VALUE_RE.search(text)
    return f"{tag}: {val.group(2)}" if val else tag


def blocks(rows, new_file, deleted_file):
    """Groups changed rows into complete XML elements; a block is committed all or nothing."""
    changed = [r for r in rows if r[0] != "c"]
    if not changed:
        return []
    if new_file or deleted_file:
        return [{"label": "Whole new file" if new_file else "Delete the file", "ids": [r[3] for r in changed],
                 "lines": [r[4] for r in changed]}]
    out, cur, da, dd = [], [], 0, 0
    for i, r in enumerate(rows):
        if r[0] == "c":
            continue
        cur.append(r)
        if r[0] == "a":
            da += depth_delta(r[4])
        else:
            dd += depth_delta(r[4])
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        # a removed element directly followed by added lines is a modification: keep them in one block
        if da == 0 and dd == 0 and not (r[0] == "d" and nxt is not None and nxt[0] == "a"):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return [{"label": block_label([r[4] for r in b if r[0] == "a"] or [r[4] for r in b]),
             "ids": [r[3] for r in b], "lines": [r[4] for r in b if r[0] == "a"]} for b in out]


# ---------------------------------------------------------------- what a file is and what it references
def member_of(path):
    rel = path[len(ROOT_PREFIX):] if path.startswith(ROOT_PREFIX) else path
    parts = rel.split("/")
    base = parts[-1]
    name = re.sub(r"\.(field|object|validationRule|recordType|listView|layout|flexipage|permissionset|flow|"
                  r"cls|trigger|tab|app|labels|profile)(-meta)?\.xml$", "", base)
    name = re.sub(r"(\.cls|\.trigger)$", "", name)
    folder = parts[0]
    if folder == "objects" and len(parts) >= 3:
        obj = parts[1]
        sub = parts[2]
        kinds = {"fields": "CustomField", "validationRules": "ValidationRule", "recordTypes": "RecordType",
                 "listViews": "ListView", "compactLayouts": "CompactLayout", "webLinks": "WebLink",
                 "businessProcesses": "BusinessProcess", "fieldSets": "FieldSet"}
        if sub in kinds:
            return f"{kinds[sub]}:{obj}.{name}", kinds[sub], name
        return f"CustomObject:{obj}", "CustomObject", obj
    folders = {"layouts": "Layout", "flexipages": "FlexiPage", "permissionsets": "PermissionSet", "flows": "Flow",
               "classes": "ApexClass", "triggers": "ApexTrigger", "tabs": "CustomTab", "applications":
               "CustomApplication", "lwc": "LightningComponentBundle", "aura": "AuraDefinitionBundle",
               "profiles": "Profile", "aiAuthoringBundles": "AiAuthoringBundle", "labels": "CustomLabels",
               "globalValueSets": "GlobalValueSet", "permissionsetgroups": "PermissionSetGroup",
               "genAiPromptTemplates": "GenAiPromptTemplate", "quickActions": "QuickAction"}
    t = folders.get(folder, folder)
    if t in ("LightningComponentBundle", "AuraDefinitionBundle", "AiAuthoringBundle") and len(parts) > 1:
        name = parts[1]
    name = re.sub(r"\.(globalValueSet|permissionsetgroup|genAiPromptTemplate|quickAction)-meta\.xml$", "", name)
    if t == "Layout":
        name = name.replace("%28", "(").replace("%29", ")")
    return f"{t}:{name}", t, name


def field_refs(path, lines, whole=None):
    text = "".join(lines)
    refs = set()
    obj = re.search(r"<sobjectType>(\w+)</sobjectType>", whole if whole is not None else text)
    for f in re.findall(r"Record\.(\w+__c)\b", text):
        if obj:
            refs.add(f"{obj.group(1)}.{f}")
    for o, f in re.findall(r"<field>(\w+)\.(\w+__c)</field>", text):
        refs.add(f"{o}.{f}")
    if "/layouts/" in path:
        lay_obj = os.path.basename(path).split("-")[0]
        for f in re.findall(r"<field>(\w+__c)</field>", text):
            refs.add(f"{lay_obj}.{f}")
    return sorted(refs)


def field_path(ref):
    o, f = ref.split(".", 1)
    return f"{ROOT_PREFIX}objects/{o}/fields/{f}.field-meta.xml"


# ---------------------------------------------------------------- build
def build(args):
    left, right = side_reader(args.left), side_reader(args.right)
    if args.paths_from_right:
        paths = side_paths(args.right)
    elif args.left.startswith("ref:") and args.right.startswith("ref:"):
        out = subprocess.run(["git", "diff", "--name-only", args.left[4:], args.right[4:], "--", "force-app"],
                             capture_output=True, text=True).stdout.split()
        paths = set(out)
    else:
        paths = side_paths(args.left) | side_paths(args.right)
    if args.members:
        wanted = {m.strip() for m in args.members.split(",") if m.strip()}
        if any(m.startswith("CustomLabel:") for m in wanted):
            wanted.add("CustomLabels:CustomLabels")  # all labels live in one file
        paths = {p for p in paths if member_of(p)[0] in wanted}
    left_has = side_paths(args.left)
    right_has = side_paths(args.right)
    records = []
    for path in sorted(paths):
        if not path.startswith(ROOT_PREFIX) or path.endswith(".DS_Store"):
            continue
        a, b = left(path) or [], right(path) or []
        if a == b and not args.include_identical:
            continue
        rows = ops_with_ids(a, b)
        new_file, deleted = not a and bool(b), bool(a) and not b
        blks = blocks(rows, new_file, deleted)
        for blk in blks:
            refs = field_refs(path, blk.pop("lines"), "".join(b))
            blk["refs"] = refs
            # missing = a field created in DEV (it is on the right side) that the left side does not have yet
            blk["missing"] = [r for r in refs if field_path(r) not in left_has and field_path(r) in right_has]
        member, mtype, short = member_of(path)
        info = {"v": 1, "path": path, "left": args.left_label, "right": args.right_label, "hl": digest(a),
                "hr": digest(b), "field": member.split(":", 1)[1] if mtype == "CustomField" else None,
                "hunks": hunks(rows), "blocks": blks, "truncated": False}
        text = json.dumps(info, separators=(",", ":"))
        if len(text) > MAX_JSON:
            info["hunks"] = hunks(rows, context=0)
            text = json.dumps(info, separators=(",", ":"))
        while len(text) > MAX_JSON and info["hunks"]:
            info["hunks"].pop()
            info["truncated"] = True
            text = json.dumps(info, separators=(",", ":"))
        added = sum(1 for r in rows if r[0] == "a")
        removed = sum(1 for r in rows if r[0] == "d")
        change = "Identical" if a == b else "Added" if new_file else "Deleted" if deleted else "Modified"
        order = TYPE_ORDER.index(mtype) if mtype in TYPE_ORDER else len(TYPE_ORDER)
        records.append({"Path__c": path[:255], "Member__c": member[:255], "Metadata_Type__c": mtype[:80],
                        "Short_Name__c": short[:255], "Change__c": change, "Added__c": added, "Removed__c": removed,
                        "Sort__c": order * 1000 + len(records), "Diff_JSON__c": text})
    with open(args.out, "w") as fh:
        json.dump(records, fh)
    differ = sum(1 for r in records if r["Change__c"] != "Identical")
    print(f"{len(records)} file(s), {differ} differ")


# ---------------------------------------------------------------- apply
def apply(args):
    with open(args.sel) as fh:
        sel = json.load(fh)
    read_snap = side_reader(f"dir:{args.snap}")
    written = []
    problems = []
    for f in sel:
        path, ids = f["path"], set(f["selected"])
        a = dir_lines(".", path) or []
        b = read_snap(path) or []
        if digest(a) != f["hl"] or digest(b) != f["hr"]:
            problems.append(f"{f['member']}: the branch or your DEV org changed after you selected lines. "
                            f"Refresh My Changes and select again.")
            continue
        out = []
        for t, _, _, rid, text in ops_with_ids(a, b):
            if t == "c" or (t == "d" and rid not in ids) or (t == "a" and rid in ids):
                out.append(text)
        full = os.path.join(".", path)
        if not out:
            if os.path.exists(full):
                os.remove(full)
        else:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write("".join(out))
        written.append(path)
        print(f"applied {len(ids)} selected line(s) to {path}")
    with open(args.written, "w") as fh:
        fh.write("\n".join(written))
    if problems:
        print("\n".join(problems), file=sys.stderr)
        sys.exit(1)


# ---------------------------------------------------------------- validate
AGENT_TARGET = re.compile(r'target:\s*"(flow|apex|prompt|generatePromptResponse)://([A-Za-z0-9_]+)"')
AGENT_DEP_PATH = {"flow": "flows/{}.flow-meta.xml", "apex": "classes/{}.cls",
                  "prompt": "genAiPromptTemplates/{}.genAiPromptTemplate-meta.xml",
                  "generatePromptResponse": "genAiPromptTemplates/{}.genAiPromptTemplate-meta.xml"}
AGENT_DEP_KIND = {"flow": "Flow", "apex": "Apex class", "prompt": "prompt template",
                  "generatePromptResponse": "prompt template"}


def new_dev_fields(args):
    """Fields created in DEV that are not deployed anywhere yet (sfapi.py new-fields), or the DEV snapshot."""
    out = set()
    if getattr(args, "new_fields", None) and os.path.exists(args.new_fields):
        with open(args.new_fields) as fh:
            out |= {ln.strip() for ln in fh if "." in ln}
    return out


def trim_access(path, text, missing):
    """Profiles and permission sets: drop access entries for new fields that are not in this commit.
    Granting access to a field that doesn't exist in the target org fails the deploy, and the access belongs
    with the story that brings the field."""
    dropped = []
    def repl(m):
        f = re.search(r"<field>([^<]+)</field>", m.group(0))
        if f and f.group(1) in missing:
            dropped.append(f.group(1))
            return ""
        return m.group(0)
    text = re.sub(r"[ \t]*<fieldPermissions>.*?</fieldPermissions>\n?", repl, text, flags=re.S)
    return text, dropped


def validate(args):
    with open(args.paths) as fh:
        paths = [p for p in fh.read().split("\n") if p]
    errors, notes = [], []
    new_fields = new_dev_fields(args)
    for path in paths:
        if not os.path.exists(path):
            continue
        member = member_of(path)[2]
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        if path.endswith(".xml"):
            try:
                ET.fromstring(text.encode("utf-8"))
            except ET.ParseError as e:
                errors.append(f"{member} would not be valid XML with this selection ({e}).")
                continue

        def missing_field(ref):
            if os.path.exists(field_path(ref)):
                return False  # in the target branch already, or part of this commit
            return ref in new_fields or os.path.exists(os.path.join(args.snap, field_path(ref)))

        if "/profiles/" in path or "/permissionsets/" in path:
            refs = re.findall(r"<field>([A-Za-z0-9_]+\.[A-Za-z0-9_]+__c)</field>", text)
            gone = {r for r in refs if missing_field(r)}
            if gone:
                text, dropped = trim_access(path, text, gone)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
                notes.append(f"{member}: left out access to {', '.join(sorted(set(dropped)))} "
                             f"(not in this commit and not in {args.target})")
            continue
        for ref in field_refs(path, text.splitlines(keepends=True)):
            if missing_field(ref):
                errors.append(f"{member} uses field {ref}, which is not in this commit and not in {args.target}. "
                              f"Tick {ref.split('.', 1)[1]} in the checklist too, or leave {member} out.")
        if path.endswith(".agent"):
            for kind, name in sorted(set(AGENT_TARGET.findall(text))):
                dep = ROOT_PREFIX + AGENT_DEP_PATH[kind].format(name)
                if not os.path.exists(dep):
                    errors.append(f"Agent {member} uses {AGENT_DEP_KIND[kind]} {name}, which is not in this commit "
                                  f"and not in {args.target}. Tick it in the checklist too.")
    for n in notes:
        print(n, file=sys.stderr)
    print("\n".join(errors) if errors else "Check: XML valid, referenced fields and agent actions included")
    if errors:
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--left", required=True)
    b.add_argument("--right", required=True)
    b.add_argument("--left-label", default="")
    b.add_argument("--right-label", default="")
    b.add_argument("--paths-from-right", action="store_true")
    b.add_argument("--include-identical", action="store_true")
    b.add_argument("--members", default="", help="only files of these Type:Name members")
    b.add_argument("--out", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--sel", required=True)
    a.add_argument("--snap", required=True)
    a.add_argument("--written", required=True)
    v = sub.add_parser("validate")
    v.add_argument("--paths", required=True)
    v.add_argument("--target", required=True)
    v.add_argument("--snap", required=True, help="DEV snapshot folder (fields there are new fields)")
    v.add_argument("--new-fields", default="", help="file listing Object.Field__c created in DEV (sfapi.py new-fields)")
    args = ap.parse_args()
    {"build": build, "apply": apply, "validate": validate}[args.cmd](args)


if __name__ == "__main__":
    main()
