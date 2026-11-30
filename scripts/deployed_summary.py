#!/usr/bin/env python3
"""Summarises what a deploy delivered, for the Target Org tab: one entry per component, with field label
and data type for custom fields and New/Updated against the commit before the push.
Usage: deployed_summary.py <delta folder> <commit before the push>"""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from da_diff import member_of  # noqa: E402

delta, before = sys.argv[1], sys.argv[2]
out = []
for dp, _, fns in os.walk(os.path.join(delta, "force-app")):
    for fn in sorted(fns):
        full = os.path.join(dp, fn)
        rel = os.path.relpath(full, delta)
        member, mtype, short = member_of(rel)
        existed = subprocess.run(["git", "cat-file", "-e", f"{before}:{rel}"], capture_output=True).returncode == 0
        item = {"member": member, "type": mtype, "name": short, "status": "Updated" if existed else "New"}
        if mtype == "CustomField":
            text = open(full, encoding="utf-8").read()
            tag = lambda t: (re.search(rf"<{t}>([^<]*)</{t}>", text) or [None, ""])[1]
            dtype = tag("type")
            if tag("precision"):
                dtype += f"({tag('precision')},{tag('scale') or 0})"
            elif tag("length"):
                dtype += f"({tag('length')})"
            item.update({"label": tag("label"), "dataType": dtype, "object": member.split(":")[1].split(".")[0]})
        out.append(item)
# one readable line per component (shown on the Deployment Request record)
for i in out:
    if i["type"] == "CustomField":
        print(f"{i['status']} · Field {i['label']} ({i['object']}.{i['name']}) · {i['dataType']}")
    else:
        print(f"{i['status']} · {i['type']} {i['name']}")
