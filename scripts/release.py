#!/usr/bin/env python3
"""Release-manager work, each ending in a normal PR (checks, review, merge = deploy):

  promote  --story <branch or story number> --to uat|main
           One finished story without the rest of the environment below: its merge commit(s) into qa (or uat)
           are cherry-picked onto promote/<STORY>-<RELEASE>, made from the target. Profiles and permission sets
           cherry-pick by key. If the story depends on work that isn't in the target yet, nothing is opened.
  release  --release R26.2 --to uat|main
           Everything in the environment below as one release: release/<RELEASE> from qa (or uat), PR with
           release notes listing every story it brings.
  rollback --pr 12
           A revert PR (revert/PR-12) into the environment PR #12 went to. Merging it deploys the previous
           versions and deletes the components PR #12 added (destructive changes).

Every branch gets a Deployment Request in DEV (sfapi.py request-create) so status and notifications work.
Run from the repo root of a full clone whose origin push uses BOT_TOKEN; GH_TOKEN = BOT_TOKEN.
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LOWER = {"uat": "qa", "main": "uat"}
ENV = {"qa": "QA", "uat": "UAT", "main": "Production"}


def sh(*args, check=True, env=None):
    r = subprocess.run(list(args), capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise Fail(f"{' '.join(args[:3])} failed: {r.stderr.strip()[:400]}")
    return r


class Fail(Exception):
    pass


def sfapi(*args):
    if DRY["on"]:
        print("(dry run) DEV:", " ".join(args[:3]))
        return
    subprocess.run(["python3", os.path.join(HERE, "sfapi.py"), *args])


def gh_json(*args):
    r = sh("gh", *args, check=False)
    try:
        return json.loads(r.stdout or "null")
    except ValueError:
        return None


def remote_branch_exists(name):
    return sh("git", "ls-remote", "--exit-code", "--heads", "origin", name, check=False).returncode == 0


CURRENT = {}
DRY = {"on": False}   # --dry-run: everything local, nothing pushed, no PR, nothing written to DEV


def prepare_branch(name, start, to, requester="", description=""):
    """(Re)creates <name> from <start>. Refuses while it still has an open PR. Its request record exists from now on,
    so a failure further down reaches the developer (status + bell)."""
    if remote_branch_exists(name):
        prs = gh_json("pr", "list", "--head", name, "--state", "open", "--json", "number,url") or []
        if prs:
            raise Fail(f"{name} already has an open PR: #{prs[0]['number']} {prs[0]['url']}")
        if not DRY["on"]:
            sh("git", "push", "-q", "origin", "--delete", name)
    sh("git", "checkout", "-q", "-B", name, start)
    if requester:
        sfapi("request-create", name, to, requester, description)
        CURRENT["branch"] = name


def keyed_merges():
    sh("git", "config", "merge.sfkey.driver", f"python3 {os.path.join(HERE, 'sf_merge.py')} driver %O %A %B %P")
    with open(os.path.join(".git", "info", "attributes"), "w") as fh:
        fh.write("*.profile-meta.xml merge=sfkey\n*.permissionset-meta.xml merge=sfkey\n*.agent merge=sfkey\n"
                 "*.labels-meta.xml merge=sfkey\n")


def open_pr(name, to, title, body, requester, description):
    if DRY["on"]:
        print(f"(dry run) would push {name} and open a PR into {to}: {title}\n{body}")
        return ""
    if CURRENT.get("branch") != name:
        sfapi("request-create", name, to, requester, description)
    sh("git", "push", "-q", "origin", f"HEAD:refs/heads/{name}")
    url = sh("gh", "pr", "create", "--base", to, "--head", name, "--title", title, "--body", body).stdout.strip()
    num = url.rsplit("/", 1)[-1]
    sha = sh("git", "rev-parse", "--short", "HEAD").stdout.strip()
    sfapi("update", name, "Status__c=PR Open", f"PR_Number__c={num}", f"PR_URL__c='{url}'", f"PR_Title__c={title}",
          "PR_State__c=OPEN", "Review_Decision__c=REVIEW_REQUIRED", f"Commit_SHA__c='{sha}'")
    sfapi("event", name, "release.yml", "success", f"PR #{num} opened: {name} → {to}")
    print(f"PR #{num} {url}")
    return url


def stat(base):
    out = sh("git", "diff", "--stat=100", f"origin/{base}...HEAD", "--", "force-app").stdout.strip().splitlines()
    return "\n".join(f"    {ln.strip()}" for ln in out) or "    (no file changes)"


def story_merges(story, lower):
    """Merged PRs of the story into <lower>, oldest first."""
    if "/" in story:
        prs = gh_json("pr", "list", "--state", "merged", "--head", story, "--base", lower,
                      "--json", "number,headRefName,mergeCommit,mergedAt,title") or []
    else:
        # no --search: GitHub search reads the "-4" in "DA-4" as "exclude 4"
        prs = [p for p in gh_json("pr", "list", "--state", "merged", "--base", lower, "--limit", "300",
                                  "--json", "number,headRefName,mergeCommit,mergedAt,title") or []
               if re.match(rf"^(feature|bugfix|hotfix)/{re.escape(story)}-R", p["headRefName"], re.I)]
    return sorted(prs, key=lambda p: p["mergedAt"])


def promote(story, to, requester):
    lower = LOWER[to]
    prs = story_merges(story, lower)
    if not prs:
        raise Fail(f"{story} has no merged PR into {lower} yet, so there is nothing to promote to {ENV[to]}.")
    head = prs[-1]["headRefName"]
    name = "promote/" + head.split("/", 1)[1]
    prepare_branch(name, f"origin/{to}", to, requester, f"Promote {head.split('/', 1)[1]}")
    keyed_merges()
    env = dict(os.environ, DA_THEIRS_LABEL=story, DA_OURS_LABEL=to)
    for p in prs:
        # only the story's Salesforce changes travel; anything else (pipeline files) keeps the target's version
        sh("git", "cherry-pick", "-n", "-m", "1", p["mergeCommit"]["oid"], check=False, env=env)
        unmerged = [f for f in sh("git", "diff", "--name-only", "--diff-filter=U").stdout.split("\n") if f]
        for f in unmerged:
            if f.startswith("force-app/"):
                continue
            if sh("git", "cat-file", "-e", f":2:{f}", check=False).returncode == 0:
                sh("git", "checkout", "--ours", "--", f)
                sh("git", "add", "--", f)
            else:
                sh("git", "rm", "-q", "--cached", "--", f, check=False)
        for f in [x for x in sh("git", "diff", "--cached", "--name-only").stdout.split("\n") if x]:
            if not f.startswith("force-app/"):
                sh("git", "reset", "-q", "HEAD", "--", f, check=False)
                sh("git", "checkout", "-q", "HEAD", "--", f, check=False)
        sh("git", "clean", "-fdq", "--", ".", ":!force-app", check=False)
        left = [f for f in sh("git", "diff", "--name-only", "--diff-filter=U").stdout.split("\n") if f]
        if left:
            sh("git", "reset", "-q", "--hard", "HEAD")
            raise Fail(f"{head} can't go to {ENV[to]} on its own: the same components "
                       f"({', '.join(os.path.basename(f) for f in left)}) also hold other {ENV[lower]} work that isn't "
                       f"in {ENV[to]} yet. Release {ENV[lower]} to {ENV[to]} as a whole, or promote that other story first.")
        if sh("git", "diff", "--cached", "--quiet", check=False).returncode != 0:
            sh("git", "commit", "-q", "-m", f"Promote {head} (PR #{p['number']}) to {to}",
               "-m", f"Cherry-picked from {p['mergeCommit']['oid'][:10]}: Salesforce components only.")
    if not sh("git", "diff", "--name-only", f"origin/{to}", "HEAD", "--", "force-app").stdout.strip():
        raise Fail(f"Everything {head} changed is already in {ENV[to]}.")
    nums = ", ".join(f"#{p['number']}" for p in prs)
    title = f"Promote {head.split('/', 1)[1]} to {ENV[to]}"
    body = (f"Promotes story `{head}` (PR {nums} into `{lower}`) to `{to}` on its own, without the rest of `{lower}`: "
            f"its Salesforce components only.\nRequested by {requester} via the Agentforce Deployment Assistant.\n\n"
            f"**Changes**\n```\n{stat(to)}\n```\n\n"
            f"Merging into `{to}` deploys automatically" + (" after the production approval." if to == "main" else "."))
    return open_pr(name, to, title, body, requester, f"Promote {head.split('/', 1)[1]}")


def release(rel, to, requester):
    if not re.match(r"^R[0-9]+(\.[0-9]+)*$", rel):
        raise Fail(f"Release must look like R1, R1.1 or R26.2, not '{rel}'.")
    lower = LOWER[to]
    log = sh("git", "log", f"origin/{to}..origin/{lower}", "--merges", "--first-parent", "--format=%H%x09%s%x09%b").stdout
    stories = []
    for ln in log.splitlines():
        m = re.match(r"([0-9a-f]{40})\tMerge pull request #(\d+) from [^/]+/(\S+)\t?(.*)", ln)
        if not m or m.group(3).startswith(("backmerge/", "uat", "main", "qa")):
            continue
        # only PRs that changed Salesforce components belong in the release notes
        if sh("git", "diff", "--quiet", f"{m.group(1)}^1", m.group(1), "--", "force-app", check=False).returncode == 0:
            continue
        stories.append(f"- #{m.group(2)} `{m.group(3)}` {m.group(4).strip()}")
    if not sh("git", "diff", "--name-only", f"origin/{to}", f"origin/{lower}", "--", "force-app").stdout.strip():
        raise Fail(f"{ENV[lower]} has nothing that isn't in {ENV[to]} yet.")
    name = f"release/{rel}"
    prepare_branch(name, f"origin/{lower}", to, requester, f"Release {rel} to {ENV[to]}")
    title = f"Release {rel}: {ENV[lower]} → {ENV[to]}"
    body = (f"Release `{rel}`: everything in `{lower}` that isn't in `{to}` yet.\nRequested by {requester} via the "
            f"Agentforce Deployment Assistant.\n\n**Release notes**\n" + ("\n".join(reversed(stories)) or "- (no story PRs found)")
            + f"\n\n**Changes**\n```\n{stat(to)}\n```\n\nMerging into `{to}` deploys automatically"
            + (" after the production approval." if to == "main" else "."))
    return open_pr(name, to, title, body, requester, f"Release {rel} to {ENV[to]}")


def rollback(pr, requester):
    info = gh_json("pr", "view", str(pr), "--json", "number,state,mergeCommit,baseRefName,headRefName,title")
    if not info:
        raise Fail(f"GitHub has no PR #{pr}.")
    if info["state"] != "MERGED":
        raise Fail(f"PR #{pr} isn't merged ({info['state'].lower()}), so nothing was deployed to roll back.")
    base = info["baseRefName"]
    if base not in ENV:
        raise Fail(f"PR #{pr} went into {base}, not qa, uat or main.")
    name = f"revert/PR-{pr}"
    prepare_branch(name, f"origin/{base}", base, requester, f"Roll back PR #{pr}")
    r = sh("git", "revert", "-m", "1", "--no-edit", info["mergeCommit"]["oid"], check=False)
    if r.returncode != 0:
        files = sh("git", "diff", "--name-only", "--diff-filter=U").stdout.split()
        sh("git", "revert", "--abort", check=False)
        raise Fail(f"PR #{pr} can't be rolled back automatically: later changes in {base} touched "
                   f"{', '.join(os.path.basename(f) for f in files) or 'the same components'}. Roll those back first, "
                   f"or fix it forward with a new story.")
    title = f"Roll back PR #{pr}: {info['title']}"[:200]
    body = (f"Reverts PR #{pr} (`{info['headRefName']}` → `{base}`). Requested by {requester} via the Agentforce "
            f"Deployment Assistant.\n\nMerging this deploys the previous versions to {ENV[base]}; components that PR "
            f"#{pr} added are deleted there (destructive change).\n\n**Changes**\n```\n{stat(base)}\n```")
    return open_pr(name, base, title, body, requester, f"Roll back PR #{pr}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["promote", "release", "rollback"])
    ap.add_argument("--story", default="")
    ap.add_argument("--release", default="")
    ap.add_argument("--to", default="")
    ap.add_argument("--pr", default="")
    ap.add_argument("--requester", required=True)
    ap.add_argument("--report-branch", default="", help="request to write a failure to (the developer's current one)")
    ap.add_argument("--dry-run", action="store_true", help="only show what would happen")
    a = ap.parse_args()
    DRY["on"] = a.dry_run
    sh("git", "config", "user.name", "deployment-assistant[bot]")
    sh("git", "config", "user.email", "deployment-assistant@users.noreply.github.com")
    sh("git", "fetch", "-q", "origin", "--prune")
    try:
        if a.mode in ("promote", "release") and a.to not in LOWER:
            raise Fail("Promotions and releases go to UAT or Production.")
        if a.mode == "promote":
            promote(a.story, a.to, a.requester)
        elif a.mode == "release":
            release(a.release, a.to, a.requester)
        else:
            if not a.pr.isdigit():
                raise Fail(f"'{a.pr}' is not a PR number.")
            rollback(int(a.pr), a.requester)
    except Fail as e:
        print(f"::error::{e}")
        with open("errors.txt", "w") as fh:
            fh.write(str(e))
        where = CURRENT.get("branch") or a.report_branch
        if where:
            extra = ["Status__c=Commit Failed"] if CURRENT.get("branch") else []
            sfapi("update", where, "Error_Details__c@=errors.txt", *extra)
            sfapi("event", where, "release.yml", "error", str(e)[:250])
        sys.exit(1)


if __name__ == "__main__":
    main()
