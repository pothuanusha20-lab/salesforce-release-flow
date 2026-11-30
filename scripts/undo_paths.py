#!/usr/bin/env python3
"""Prints the files of the given components that the work branch changes against its target.
Usage: undo_paths.py <target> <comma-separated Type:Name members>
Used by undo.yml to take components out of a PR again."""
import subprocess
import sys

sys.path.insert(0, "scripts")
from da_diff import member_of  # noqa: E402

target, members = sys.argv[1], {m.strip() for m in sys.argv[2].split(",") if m.strip()}
changed = subprocess.run(["git", "diff", "--name-only", f"origin/{target}...HEAD", "--", "force-app"],
                         check=True, capture_output=True, text=True).stdout.split("\n")
for path in filter(None, changed):
    if member_of(path)[0] in members:
        print(path)
