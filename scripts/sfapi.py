#!/usr/bin/env python3
"""Writes pipeline results to the DEV org (CLI alias "dev") over the REST API.

  event <branch> <source> <level> <message>        add a Deployment_Event__c (Activity / Pipeline tabs)
  update <branch> Field=Value ...                  update the Deployment_Request__c of a work branch
  files-replace --branch B | --compare KEY ...     replace the diff files of a request or a compare
  diff-status --branch B | --compare KEY --status S [--message M]
  selections <branch>                              print the ticked lines of a request (JSON)
  leftover <branch> <components|lines>             markdown list of what stays in DEV
  target <branch>                                  the environment branch a work branch came from
  new-fields                                       Object.Field__c of every custom field created in DEV since the baseline
  request-create <branch> <target> <username> <description>   request record for a promote/release/revert branch

Environment branches (qa, uat, main) have no request record: request commands exit quietly for them.
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "v62.0"
WORK_PREFIXES = ("feature/", "bugfix/", "hotfix/", "promote/", "release/", "revert/")


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_url():
    if os.environ.get("GITHUB_RUN_ID"):
        return f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    return None


def token_from_auth_url(auth_url):
    """force://<clientId>:<clientSecret>:<refreshToken>@<host> -> (instance URL, access token)"""
    creds, _, host = auth_url[len("force://"):].rpartition("@")
    client_id, client_secret, refresh = creds.split(":", 2)
    base = host if host.startswith("http") else f"https://{host}"
    form = {"grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh}
    if client_secret:
        form["client_secret"] = client_secret
    req = urllib.request.Request(base.rstrip("/") + "/services/oauth2/token",
                                 data=urllib.parse.urlencode(form).encode(), method="POST")
    with urllib.request.urlopen(req) as r:
        res = json.loads(r.read().decode())
    return res["instance_url"].rstrip("/"), res["access_token"]


class SF:
    def __init__(self, alias="dev"):
        auth_url = os.environ.get("SF_DEV_AUTH_URL", "")
        if auth_url.startswith("force://"):
            # CI: newer CLI versions hide access tokens, so exchange the refresh token ourselves
            self.base, self.token = token_from_auth_url(auth_url)
        else:
            out = subprocess.run(["sf", "org", "display", "-o", alias, "--json"], capture_output=True, text=True).stdout
            res = json.loads(out)["result"]
            self.base, self.token = res["instanceUrl"].rstrip("/"), res["accessToken"]

    def call(self, method, path, body=None):
        url = path if path.startswith("http") else self.base + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                txt = r.read().decode()
                return json.loads(txt) if txt else None
        except urllib.error.HTTPError as e:
            raise SystemExit(f"Salesforce {method} {path.split('?')[0]} failed: {e.code} {e.read().decode()[:600]}")

    def query(self, soql):
        res = self.call("GET", f"/services/data/{API}/query?q=" + urllib.parse.quote(soql))
        out = res["records"]
        while not res.get("done", True):
            res = self.call("GET", res["nextRecordsUrl"])
            out += res["records"]
        return out

    def create(self, sobject, records):
        ids = []
        for i in range(0, len(records), 200):
            chunk = [dict({"attributes": {"type": sobject}}, **r) for r in records[i:i + 200]]
            for res in self.call("POST", f"/services/data/{API}/composite/sobjects",
                                 {"allOrNone": True, "records": chunk}):
                if not res.get("success"):
                    raise SystemExit(f"create {sobject} failed: {res}")
                ids.append(res["id"])
        return ids

    def update(self, sobject, rid, fields):
        self.call("PATCH", f"/services/data/{API}/sobjects/{sobject}/{rid}", fields)

    def delete(self, ids):
        for i in range(0, len(ids), 200):
            self.call("DELETE", f"/services/data/{API}/composite/sobjects?allOrNone=false&ids=" + ",".join(ids[i:i + 200]))


def q(v):
    return "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'"


def request_id(sf, branch):
    if not branch or not branch.startswith(WORK_PREFIXES):
        return None
    recs = sf.query(f"SELECT Id FROM Deployment_Request__c WHERE Branch_Name__c = {q(branch)} LIMIT 1")
    return recs[0]["Id"] if recs else None


def typed(v):
    if v == "":
        return None
    try:
        return json.loads(v) if v[0] in "-0123456789tfn[{" else v
    except (ValueError, IndexError):
        return v


def cmd_event(a):
    sf = SF()
    rid = request_id(sf, a.branch)
    if not rid:
        print(f"No request record for {a.branch}; event not stored")
        return
    sf.create("Deployment_Event__c", [{"Request__c": rid, "At__c": now(), "Source__c": a.source[:80],
                                       "Level__c": a.level, "Message__c": a.message[:255], "Run_URL__c": run_url()}])
    print(f"event: {a.message}")


def cmd_update(a):
    sf = SF()
    rid = request_id(sf, a.branch)
    if not rid:
        print(f"No request record for {a.branch}")
        return
    fields = {}
    for kv in a.values:
        k, _, v = kv.partition("=")
        if k.endswith("@"):          # Field@=path: the field gets the file's text as is
            with open(v) as fh:
                fields[k[:-1]] = fh.read()
        else:
            fields[k] = typed(v)
    sf.update("Deployment_Request__c", rid, fields)
    print(f"updated {a.branch}: {', '.join(fields)}")


def cmd_files_replace(a):
    sf = SF()
    with open(a.files) as fh:
        files = json.load(fh)
    if a.branch:
        rid = request_id(sf, a.branch)
        if not rid:
            raise SystemExit(f"No request record for {a.branch}")
        old_parts = sf.query(f"SELECT Id FROM Deployment_Part__c WHERE Request__c = {q(rid)}")
        sf.delete([r["Id"] for r in old_parts])
        old = sf.query(f"SELECT Id FROM Deployment_File__c WHERE Request__c = {q(rid)} AND Compare__c = null")
        sf.delete([r["Id"] for r in old])
        for f in files:
            f["Request__c"] = rid
            f["Selected__c"] = "[]"
            f["Selected_Count__c"] = 0
        file_ids = sf.create("Deployment_File__c", files)
        sf.create("Deployment_Part__c", build_parts(rid, files, file_ids))
        sf.update("Deployment_Request__c", rid, {"Diff_Status__c": "Ready", "Diff_Updated_At__c": now(),
                                                 "Selection_Status__c": None, "Selection_Problems__c": None,
                                                 "Selected_Lines__c": 0})
    else:
        recs = sf.query(f"SELECT Id FROM Deployment_Compare__c WHERE Key__c = {q(a.compare)} LIMIT 1")
        fields = {"Name": a.compare, "Left__c": a.left, "Right__c": a.right, "Status__c": "Ready",
                  "Message__c": None, "Updated_At__c": now(), "Run_URL__c": run_url(), "Files_Total__c": len(files),
                  "Files_Differ__c": sum(1 for f in files if f["Change__c"] != "Identical")}
        if recs:
            cid = recs[0]["Id"]
            old = sf.query(f"SELECT Id FROM Deployment_File__c WHERE Compare__c = {q(cid)}")
            sf.delete([r["Id"] for r in old])
        else:
            cid = sf.create("Deployment_Compare__c", [dict(fields, Key__c=a.compare)])[0]
        for f in files:
            f["Compare__c"] = cid
        sf.create("Deployment_File__c", files)
        sf.update("Deployment_Compare__c", cid, fields)
    print(f"stored {len(files)} file(s)")


def preview(ids, rows, max_lines=60, max_chars=3000):
    """The part's lines like git diff: '+ ' added, '- ' removed, common indentation removed."""
    lines = [(rows[i][0], rows[i][1]) for i in ids if i in rows]
    if not lines:
        return None
    indent = min((len(t) - len(t.lstrip()) for _, t in lines if t.strip()), default=0)
    out = [("+ " if k == "a" else "- ") + t[indent:] for k, t in lines[:max_lines]]
    if len(lines) > max_lines:
        out.append(f"... ({len(lines) - max_lines} more lines)")
    text = "\n".join(out)
    return text if len(text) <= max_chars else text[:max_chars] + "\n... (cut)"


def build_parts(rid, files, file_ids):
    """One Deployment_Part__c per XML block, numbered 1..n across files; Needs__c = parts with new fields it uses."""
    parts, field_part = [], {}
    for f, fid in zip(files, file_ids):
        d = json.loads(f["Diff_JSON__c"])
        rows = {r[3]: (r[0], r[4]) for h in d.get("hunks", []) for r in h["rows"] if r[3]}
        for b in d.get("blocks", []):
            n = len(parts) + 1
            whole = b["label"] in ("Whole new file", "Delete the file")
            if whole and d.get("field"):
                field_part[d["field"]] = n
            parts.append({"Request__c": rid, "File__c": fid, "Number__c": n, "Label__c": b["label"][:255],
                          "Short_Name__c": f["Short_Name__c"], "Member__c": f["Member__c"],
                          "Field__c": d.get("field") if whole else None, "Lines__c": len(b["ids"]),
                          "Line_Ids__c": json.dumps(b["ids"]), "Selected__c": False, "_missing": b.get("missing", []),
                          "Preview__c": preview(b["ids"], rows)})
    for p in parts:
        needs = sorted({field_part[m] for m in p.pop("_missing") if m in field_part})
        p["Needs__c"] = ",".join(str(n) for n in needs) or None
    return parts


def cmd_diff_status(a):
    sf = SF()
    if a.branch:
        rid = request_id(sf, a.branch)
        if rid:
            sf.update("Deployment_Request__c", rid, {"Diff_Status__c": a.status})
    else:
        recs = sf.query(f"SELECT Id FROM Deployment_Compare__c WHERE Key__c = {q(a.compare)} LIMIT 1")
        if recs:
            sf.update("Deployment_Compare__c", recs[0]["Id"], {"Status__c": a.status, "Message__c": (a.message or "")[:255],
                                                              "Updated_At__c": now(), "Run_URL__c": run_url()})


def cmd_selections(a):
    """Ticked lines per file: the lines sent from the My Changes tab (Deployment_File__c.Selected__c, a JSON list
    of line ids) plus any parts selected in the chat (Deployment_Part__c.Selected__c)."""
    sf = SF()
    rid = request_id(sf, a.branch)
    if not rid:
        raise SystemExit(f"No request record for {a.branch}")
    by_file = {}
    for f in sf.query("SELECT Id, Selected__c FROM Deployment_File__c "
                      f"WHERE Request__c = {q(rid)} AND Compare__c = null AND Selected_Count__c > 0"):
        by_file.setdefault(f["Id"], set()).update(json.loads(f["Selected__c"] or "[]"))
    for p in sf.query("SELECT File__c, Line_Ids__c FROM Deployment_Part__c "
                      f"WHERE Request__c = {q(rid)} AND Selected__c = true"):
        by_file.setdefault(p["File__c"], set()).update(json.loads(p["Line_Ids__c"] or "[]"))
    out = []
    if by_file:
        ids = ",".join(q(i) for i in by_file)
        for r in sf.query(f"SELECT Id, Path__c, Member__c, Diff_JSON__c FROM Deployment_File__c WHERE Id IN ({ids})"):
            d = json.loads(r["Diff_JSON__c"])
            out.append({"path": r["Path__c"], "member": r["Member__c"], "selected": sorted(by_file[r["Id"]]),
                        "hl": d["hl"], "hr": d["hr"]})
    json.dump(out, sys.stdout)


def cmd_leftover(a):
    """Markdown list of what stays in DEV: unticked lines (lines mode) or left-out components."""
    sf = SF()
    rid = request_id(sf, a.branch)
    if not rid:
        return
    if a.mode == "lines":
        for p in sf.query("SELECT Number__c, Short_Name__c, Label__c, Lines__c FROM Deployment_Part__c "
                          f"WHERE Request__c = {q(rid)} AND Selected__c = false ORDER BY Number__c"):
            print(f"- part {int(p['Number__c'])}: `{p['Short_Name__c']}` {p['Label__c']} ({int(p['Lines__c'] or 0)} lines)")
    else:
        for r in sf.query("SELECT Member__c FROM Deployment_Component__c "
                          f"WHERE Request__c = {q(rid)} AND Included__c = false ORDER BY Name"):
            print(f"- `{r['Member__c']}`")


def cmd_target(a):
    """Prints the environment branch (qa, uat, main) a work branch was created from, or nothing."""
    try:
        sf = SF()
        rid = request_id(sf, a.branch)
        if rid:
            recs = sf.query(f"SELECT Target_Branch__c FROM Deployment_Request__c WHERE Id = {q(rid)}")
            print(recs[0]["Target_Branch__c"] or "")
    except (SystemExit, Exception) as e:  # noqa: BLE001
        print(f"::warning::Could not read the target of {a.branch}: {e}", file=sys.stderr)


def cmd_exclude(a):
    """Components taken out of the PR again (undo.yml): they count as left out, so the checklist offers them again."""
    sf = SF()
    rid = request_id(sf, a.branch)
    if not rid:
        print(f"No request record for {a.branch}")
        return
    members = [m.strip() for m in a.members.split(",") if m.strip()]
    for m in members:
        recs = sf.query(f"SELECT Id FROM Deployment_Component__c WHERE Request__c = {q(rid)} AND Member__c = {q(m)}")
        if recs:
            for r in recs:
                sf.update("Deployment_Component__c", r["Id"], {"Included__c": False, "Resolved__c": False})
        else:
            dev = sf.query(f"SELECT Developer__c FROM Deployment_Request__c WHERE Id = {q(rid)}")[0]["Developer__c"]
            sf.create("Deployment_Component__c", [{"Request__c": rid, "Developer__c": dev, "Member__c": m,
                                                   "Included__c": False, "Resolved__c": False}])
    print(f"excluded: {', '.join(members)}")


def cmd_new_fields(a):
    """Fields created in DEV after the DA baseline: they exist nowhere else until a PR brings them."""
    sf = SF()
    base = sf.query("SELECT Changes_Since__c FROM DA_Setting__mdt WHERE DeveloperName = 'Default'")
    since = (base[0].get("Changes_Since__c") if base else None) or "2000-01-01T00:00:00Z"
    since = since.replace("+0000", "Z").split(".")[0].rstrip("Z") + "Z"
    soql = ("SELECT DeveloperName, EntityDefinition.QualifiedApiName FROM CustomField "
            f"WHERE CreatedDate > {since} AND NamespacePrefix = null")
    res = sf.call("GET", f"/services/data/{API}/tooling/query?q=" + urllib.parse.quote(soql))
    for r in res.get("records", []):
        ent = (r.get("EntityDefinition") or {}).get("QualifiedApiName")
        if ent:
            print(f"{ent}.{r['DeveloperName']}__c")


def cmd_request_create(a):
    """A request record for a branch the pipeline creates (promotion, release, rollback), so status,
    events and notifications work for it like for any work branch. Its Last_Active_At__c is old on purpose:
    the current story is the newest one (Flow sorts empty dates first), and switching to it makes it current."""
    sf = SF()
    users = sf.query(f"SELECT Id FROM User WHERE Username = {q(a.username)} LIMIT 1")
    rec = {"Branch_Name__c": a.branch, "Target_Branch__c": a.target, "Status__c": "Committing",
           "Description__c": a.description[:80], "Branch_Created_At__c": now(), "Last_Active_At__c": "2000-01-01T00:00:00Z",
           "Developer__c": users[0]["Id"] if users else None}
    old = sf.query(f"SELECT Id FROM Deployment_Request__c WHERE Branch_Name__c = {q(a.branch)} LIMIT 1")
    if old:
        sf.update("Deployment_Request__c", old[0]["Id"], dict(rec, PR_Number__c=None, PR_URL__c=None, PR_State__c=None,
                                                             Error_Details__c=None, Deployed_At__c=None))
        print(f"request reused for {a.branch}")
    else:
        sf.create("Deployment_Request__c", [rec])
        print(f"request created for {a.branch}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("event")
    for n in ("branch", "source", "level", "message"):
        e.add_argument(n)
    u = sub.add_parser("update")
    u.add_argument("branch")
    u.add_argument("values", nargs="*")
    fr = sub.add_parser("files-replace")
    fr.add_argument("--branch")
    fr.add_argument("--compare")
    fr.add_argument("--left", default="")
    fr.add_argument("--right", default="")
    fr.add_argument("--files", required=True)
    ds = sub.add_parser("diff-status")
    ds.add_argument("--branch")
    ds.add_argument("--compare")
    ds.add_argument("--status", required=True)
    ds.add_argument("--message", default="")
    s = sub.add_parser("selections")
    s.add_argument("branch")
    tg = sub.add_parser("target")
    tg.add_argument("branch")
    ex = sub.add_parser("exclude")
    ex.add_argument("branch")
    ex.add_argument("members")
    lo = sub.add_parser("leftover")
    lo.add_argument("branch")
    lo.add_argument("mode")
    sub.add_parser("new-fields")
    rc = sub.add_parser("request-create")
    for n in ("branch", "target", "username", "description"):
        rc.add_argument(n)
    a = ap.parse_args()
    if a.cmd in ("event", "update", "diff-status", "exclude"):
        # status write-back must never fail a pipeline step
        try:
            {"event": cmd_event, "update": cmd_update, "diff-status": cmd_diff_status, "exclude": cmd_exclude}[a.cmd](a)
        except (SystemExit, Exception) as e:  # noqa: BLE001
            print(f"::warning::Could not write to the DEV org ({a.cmd}): {e}")
        return
    {"event": cmd_event, "update": cmd_update, "files-replace": cmd_files_replace, "diff-status": cmd_diff_status,
     "selections": cmd_selections, "leftover": cmd_leftover, "target": cmd_target, "new-fields": cmd_new_fields,
     "request-create": cmd_request_create}[a.cmd](a)


if __name__ == "__main__":
    main()
