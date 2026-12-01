#!/usr/bin/env python3
"""Merge conflicts between a work branch and its environment branch, handled like a release engineer would.

  check --base qa [--head <branch>]
      After something lands in qa/uat/main: every open work-branch PR into it is checked.
      - behind but no conflict  -> GitHub "Update branch" (target merged in), checks run again
      - conflict, all safe      -> merged by key (profiles, permission sets, labels), by topic (Agent Script)
                                   or by line (anything else git can merge), pushed, checks run again
      - a real clash            -> nothing is pushed; the first question is stored on the request in DEV and
                                   the developer is notified (bell); the agent asks it ("fix my conflict")
  resolve --branch <branch> [--answers "id=mine;id=theirs"] [--requester <username>]
      Brings the target into the branch with the answers given so far; pushes when nothing is open,
      otherwise stores the next question.

Run from the repo root of a full clone (fetch-depth 0) whose origin push uses BOT_TOKEN.
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sf_merge  # noqa: E402

WORK = ("feature/", "bugfix/", "hotfix/", "promote/", "release/", "revert/")
KEYED = ("*.profile-meta.xml", "*.permissionset-meta.xml", "*.agent", "*.labels-meta.xml")


def sh(*args, check=True, env=None, capture=True):
    r = subprocess.run(list(args), capture_output=capture, text=True, env=env)
    if check and r.returncode != 0:
        raise SystemExit(f"{' '.join(args)} failed: {r.stderr.strip()[:500]}")
    return r


def sfapi(*args):
    sh("python3", os.path.join(HERE, "sfapi.py"), *args, check=False)


def gh_json(*args):
    r = sh("gh", *args, check=False)
    try:
        return json.loads(r.stdout or "null")
    except ValueError:
        return None


def target_of(branch):
    r = sh("bash", os.path.join(HERE, "target-of.sh"), branch, check=False)
    return r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""


def names(paths):
    return ", ".join(dict.fromkeys(sf_merge.member_label(p) for p in paths)) or "some files"


def conflicted_files(base_ref, head_ref):
    r = sh("git", "merge-tree", "--write-tree", "--name-only", "--no-messages", base_ref, head_ref, check=False)
    if r.returncode == 0:
        return []
    return [ln for ln in r.stdout.splitlines()[1:] if ln.strip()]


def brings_nothing(base_ref, head_ref):
    """True when merging head into base changes nothing: everything in the PR already reached base another way
    (for example a story promoted on its own, then released with the rest)."""
    r = sh("git", "merge-tree", "--write-tree", "--no-messages", base_ref, head_ref, check=False)
    if r.returncode != 0 or not r.stdout.split():
        return False
    return r.stdout.split()[0] == sh("git", "rev-parse", f"{base_ref}^{{tree}}").stdout.strip()


def pr_number(head, base):
    prs = gh_json("pr", "list", "--head", head, "--base", base, "--state", "open", "--json", "number") or []
    return prs[0]["number"] if prs else None


def store_question(branch, base, pr, clash, files, waiting_more=False):
    q = clash["question"]
    with open("question.txt", "w") as fh:
        fh.write(q)
    label = f"PR #{pr}" if pr else branch
    detail = (f"{label} is in conflict with {base} in {names(files)}. One decision is needed: {q}")
    with open("conflict.txt", "w") as fh:
        fh.write(detail)
    sfapi("update", branch, "Status__c=Conflict", "Conflict_Question__c@=question.txt",
          f"Conflict_Clash__c={clash['id']}", "Error_Details__c@=conflict.txt")
    msg = (f"One more decision needed on {label}" if waiting_more else
           f"{label} is in conflict with {base} in {names(files)}: one decision needed, ask the agent to fix the conflict")
    sfapi("event", branch, "conflicts", "error", msg[:250])
    print(detail)


def merge_with_driver(branch, base, answers):
    """Merges origin/<base> into the checked-out branch. -> (open_clashes, notes, unmerged_paths)"""
    tmp = os.environ.get("RUNNER_TEMP", "/tmp")
    clashes_file, log_file = os.path.join(tmp, "clashes.jsonl"), os.path.join(tmp, "merge-log.jsonl")
    for p in (clashes_file, log_file):
        if os.path.exists(p):
            os.remove(p)
    sh("git", "config", "merge.sfkey.name", "Salesforce keyed merge")
    sh("git", "config", "merge.sfkey.driver", f"python3 {os.path.join(HERE, 'sf_merge.py')} driver %O %A %B %P")
    attrs = os.path.join(".git", "info", "attributes")
    os.makedirs(os.path.dirname(attrs), exist_ok=True)
    with open(attrs, "w") as fh:
        fh.write("".join(f"{g} merge=sfkey\n" for g in KEYED))
    env = dict(os.environ, DA_ANSWERS=answers, DA_CLASHES=clashes_file, DA_LOG=log_file,
               DA_OURS_LABEL="your branch", DA_THEIRS_LABEL=base)
    sh("git", "merge", "--no-ff", "--no-commit", f"origin/{base}", check=False, env=env)
    clashes = [json.loads(ln) for ln in open(clashes_file)] if os.path.exists(clashes_file) else []
    notes = [json.loads(ln)["note"] for ln in open(log_file)] if os.path.exists(log_file) else []
    unmerged = sh("git", "diff", "--name-only", "--diff-filter=U").stdout.split("\n")
    unmerged = [u for u in unmerged if u]
    ans = sf_merge.parse_answers(answers)
    keyed_open = {c["path"] for c in clashes}
    for path in unmerged:
        if path in keyed_open:
            continue
        cid = sf_merge.clash_id(path, "file")
        choice = ans.get(cid)
        if choice in ("mine", "theirs"):
            stage = ":2:" if choice == "mine" else ":3:"
            exists = sh("git", "cat-file", "-e", f"{stage}{path}", check=False).returncode == 0
            if exists:
                sh("git", "checkout", "--ours" if choice == "mine" else "--theirs", "--", path)
                sh("git", "add", "--", path)
            else:
                sh("git", "rm", "-q", "--", path)
            notes.append(f"{sf_merge.member_label(path)}: kept {'your' if choice == 'mine' else base + chr(39) + 's'} version as you chose")
        else:
            clashes.append({"id": cid, "path": path, "key": "file",
                            "question": f"Your branch and {base} both changed the same lines of "
                                        f"{sf_merge.member_label(path)}. Keep your version of that file or {base}'s?"})
    return clashes, notes, unmerged


def finish(branch, base, pr, notes, requester, auto):
    who = f" with {requester}" if requester else ""
    summary = "; ".join(notes) or "no overlapping changes"
    sh("git", "commit", "-q", "-m", f"Merge {base} into {branch}",
       "-m", f"Conflicts resolved by the Deployment Assistant{who}: {summary}")
    sh("git", "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    label = f"PR #{pr}" if pr else branch
    sfapi("update", branch, "Status__c=PR Open", "Conflict_Question__c=", "Conflict_Clash__c=",
          "Conflict_Answers__c=", "Error_Details__c=")
    how = "merged safely by itself" if auto else "resolved"
    sfapi("event", branch, "conflicts", "success",
          f"Conflict with {base} {how}: {summary}. {label}'s checks run again"[:250])
    print(f"{branch}: {how}: {summary}")


def resolve(branch, answers, requester, base=None, auto=False):
    base = base or target_of(branch)
    if not base:
        raise SystemExit(f"Cannot tell which environment {branch} merges into")
    sh("git", "fetch", "-q", "origin", base, branch)
    sh("git", "checkout", "-q", "-B", branch, f"origin/{branch}")
    pr = pr_number(branch, base)
    clashes, notes, unmerged = merge_with_driver(branch, base, answers)
    if clashes:
        sh("git", "merge", "--abort", check=False)
        store_question(branch, base, pr, clashes[0], [c["path"] for c in clashes] or unmerged,
                       waiting_more=bool(answers))
        return "question"
    if sh("git", "diff", "--cached", "--quiet", check=False).returncode == 0 and \
            sh("git", "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode != 0:
        print(f"{branch} already has everything from {base}")
        sfapi("update", branch, "Conflict_Question__c=", "Conflict_Clash__c=", "Conflict_Answers__c=")
        return "up-to-date"
    finish(branch, base, pr, notes, requester, auto)
    return "resolved"


def check(base, only_head=None):
    sh("git", "fetch", "-q", "origin", "--prune")
    prs = gh_json("pr", "list", "--base", base, "--state", "open", "--json", "number,headRefName") or []
    for p in prs:
        head = p["headRefName"]
        if only_head and head != only_head:
            continue
        if not head.startswith(WORK):
            continue  # environment-to-environment PRs are handled by back-merge.yml
        files = conflicted_files(f"origin/{base}", f"origin/{head}")
        if not files and brings_nothing(f"origin/{base}", f"origin/{head}"):
            n = p["number"]
            sh("gh", "pr", "close", str(n), "--comment",
               f"Everything in this PR is already in `{base}` (it arrived through another PR), so there's nothing "
               f"left to merge. Closed automatically; nothing is lost.", check=False)
            sfapi("update", head, "Status__c=Closed", "PR_State__c=closed")
            sfapi("event", head, "conflicts", "info", f"PR #{n} closed: everything in it is already in {base}")
            print(f"PR #{n} ({head}) brings nothing new to {base}: closed")
            continue
        behind = int(sh("git", "rev-list", "--count", f"origin/{head}..origin/{base}").stdout.strip() or 0)
        if files:
            print(f"PR #{p['number']} ({head}) conflicts with {base} in: {', '.join(files)}")
            resolve(head, "", "", base=base, auto=True)
        elif behind:
            r = sh("gh", "api", "-X", "PUT", f"repos/{{owner}}/{{repo}}/pulls/{p['number']}/update-branch", check=False)
            ok = r.returncode == 0
            print(f"PR #{p['number']} ({head}) was {behind} commit(s) behind {base}: update-branch {'started' if ok else 'failed'}")
            if ok:
                sfapi("event", head, "conflicts", "info",
                      f"PR #{p['number']} was behind {base}: brought the latest {base} into {head}; checks run again")
        else:
            print(f"PR #{p['number']} ({head}) is up to date with {base}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--base", required=True)
    c.add_argument("--head", default="")
    r = sub.add_parser("resolve")
    r.add_argument("--branch", required=True)
    r.add_argument("--answers", default="")
    r.add_argument("--requester", default="")
    a = ap.parse_args()
    sh("git", "config", "user.name", "deployment-assistant[bot]")
    sh("git", "config", "user.email", "deployment-assistant@users.noreply.github.com")
    if a.cmd == "check":
        check(a.base, a.head or None)
    else:
        resolve(a.branch, a.answers, a.requester)


if __name__ == "__main__":
    main()
