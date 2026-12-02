#!/usr/bin/env python3
"""Verifier pass: an agent that did not write the code passes the exact commit.

Green checks and a bot review are not a verdict. An agent-lane pull request
merges only after a verifier records a verdict on the pull request's current
head commit. Her verdicts (pstack shipping.md): PASS, PASS+NOTES or FAIL.

  PASS         nothing to fix
  PASS+NOTES   mergeable; the notes are things worth doing that don't block
  FAIL         blocks. Only three things block: a bug a user would hit, a
               failed check, or a shipped doc that is wrong.

The verdict is a GitHub commit status:

  context      "Verifier pass"
  state        success for PASS and PASS+NOTES, failure for FAIL
  description  "<VERDICT> <first 12 of the sha> by <verifier>: <one line>"
  commit       the pull request's head commit, and only that one

and the full report goes on the pull request as a comment. The report must name
the full head commit: a result that doesn't record the commit it covers doesn't
count ("a gap does not count as a pass").

A status belongs to one commit, so any new push leaves the new head with no
pass and the merge waits again. Unlike a check that reruns on a review, a status
has one current value per commit, so an old red result can't block a later
pass (the vault's PR 41 lesson).

The verifier must be named in .github/lane/verifiers (Dalaun's lane), must not
be the pull request's author, and must not have authored or committed any of
its commits. Copilot and other review bots never count (her rule: a bot review
is not a verdict).

  verifier_pass.py --post --pr N --sha SHA --as LOGIN --verdict V --note "..."
                   --report FILE [--asked-by LOGIN]
      run by the verifier-pass workflow with the verifier badge's token, after
      the verifier's run. Refuses if SHA is not the current head, LOGIN or the
      agent that asked (--asked-by) wrote any of it, the report doesn't name
      the full head commit, or (for a pass) a check in GREEN_FIRST isn't green
      on that commit, or a check case the pull request adds has no "KB:" line
      in the report showing it RED on a known-bad input. Never run by the author.
  verifier_pass.py --session-pr --pr N
      exit 0 and print the head commit only if a Claude chat session wrote the
      pull request (GitHub's own Claude-app stamp on it, see acted_as), it comes
      from this repository and it is ready, not a draft. verifier-run.yml runs
      this before the foundation badge verifies it. Anything else, or a missing
      stamp, is a refusal.
  verifier_pass.py --check --pr N
      say whether the pull request's head has a valid pass (exit 0) or not (1)
  verifier_pass.py --audit-recent --since-last-success
      every pull request merged since the last successful audit (less an hour
      of overlap; every merge on record if no audit has succeeded yet): if
      anyone but Dalaun merged it, its merged head had to carry a valid pass.
      "Dalaun merged it" means GitHub's record of the merge shows his account
      with no app stamp; a merge pressed through the Claude app is an agent
      pressing merge, which is always red.
      Exit 1 otherwise, so the audit shows red. A missed or failed audit widens
      the next one instead of leaving merges unaudited (missing means red).
      (A merge made by github-actions starts no push workflow, so the audit
      runs on a schedule, not on the merge.)
  verifier_pass.py --audit-recent --days N
      the same over the last N days only, for a run by hand.
  verifier_pass.py --selftest

Standard library only. Needs GH_TOKEN and GITHUB_REPOSITORY (or --repo).
"""

from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTEXT = "Verifier pass"
OWNER = "dalaun"
VERIFIERS = ROOT / ".github" / "lane" / "verifiers"
# A pass needs these checks green on the same commit first: the lane guard
# (it is an agent-lane pull request) and the keystone checks (the gates ran).
GREEN_FIRST = ["lane-guard", "keystone"]
VERDICTS = {"PASS": "success", "PASS+NOTES": "success", "FAIL": "failure"}
NEVER = {"copilot", "copilot-pull-request-reviewer[bot]", "copilot-swe-agent[bot]", "github-actions[bot]"}
# Badges that write pull requests or run errands here. None of them may be a
# verifier: a listed login can post the status directly, skipping --post's checks.
WRITER_BADGES = {"dalaun-finchdagen-claude[bot]", "dalaun-northstar-claude[bot]",
                 "dalaun-northstar-grokbot[bot]", "dalaun-northstar-muse[bot]"}


# Who really acted. GitHub stamps every pull request, issue, comment and event made
# through an app with that app (performed_via_github_app). Nobody can type that stamp:
# only a token from the app produces it. Claude chat sessions act on GitHub as dalaun
# through Anthropic's Claude app, so "dalaun + the Claude app's stamp" is a Claude
# session, and "dalaun with no stamp" is Dalaun himself (his phone or the website).
# Analogy: the stamp is the post office's postmark, not a "sent by staff" note the
# sender writes on the envelope. A label or a commit trailer is the note.
# Matched by the app's id, which never changes, not its name.
CLAUDE_APP_ID = 1236702          # app "claude", owner anthropics (read on PR 113, 2026-12-01)
SESSION = "claude-session"       # a Claude chat session acting as dalaun


def acted_as(obj: dict) -> str:
    """Who acted on a pull request/issue (its user) or an event (its actor), from GitHub's
    own record. dalaun + Claude app stamp = SESSION; dalaun + another app = 'app:<slug>';
    dalaun with the stamp field missing altogether = '' (can't tell, so not Dalaun:
    missing means red); anyone else = their login."""
    login = ((obj.get("user") or obj.get("actor") or {}).get("login") or "").lower()
    if login != OWNER:
        return login
    if "performed_via_github_app" not in obj:
        return ""
    app = obj.get("performed_via_github_app")
    if not app:
        return OWNER
    if app.get("id") == CLAUDE_APP_ID:
        return SESSION
    return f"app:{app.get('slug') or app.get('id') or 'unknown'}"


def allowed_verifiers(text: str) -> set:
    return {ln.split("#", 1)[0].strip().lower() for ln in text.splitlines()} - {""} - NEVER


def writers(pr: dict, commits: list, issue: dict | None = None) -> set:
    """Everyone who wrote any of the pull request. issue: the pull request's issue record,
    which carries GitHub's app stamp; a Claude session's pull request adds SESSION."""
    who = {((pr.get("user") or {}).get("login") or "").lower()}
    if issue is not None:
        who.add(acted_as(issue))
    for c in commits:
        for k in ("author", "committer"):
            login = ((c.get(k) or {}) or {}).get("login")
            if login:
                who.add(login.lower())
    return who - {""}


def valid_pass(statuses: list, head_sha: str, allowed: set, wrote: set) -> tuple:
    """Return (ok, why). statuses: the head commit's statuses, newest first (GitHub's order)."""
    for s in statuses:
        if s.get("context") != CONTEXT:
            continue
        login = ((s.get("creator") or {}).get("login") or "").lower()
        # Only the newest status per context counts, as on GitHub.
        if s.get("state") != "success":
            return False, f"the newest '{CONTEXT}' is {s.get('state')}"
        if login not in allowed:
            return False, f"'{CONTEXT}' set by {login or 'unknown'}, who is not in .github/lane/verifiers"
        if login in wrote:
            return False, f"'{CONTEXT}' set by {login}, who wrote part of this pull request"
        desc = s.get("description") or ""
        verdict = desc.split(" ", 1)[0]
        if verdict not in ("PASS", "PASS+NOTES"):
            return False, f"'{CONTEXT}' does not open with PASS or PASS+NOTES"
        if desc.split(" ")[1:2] != [head_sha[:12]]:
            return False, f"'{CONTEXT}' does not name the commit {head_sha[:12]}"
        return True, f"{verdict} by {login} on {head_sha[:12]}"
    return False, f"no '{CONTEXT}' on {head_sha[:12]}"


# A new check proves it can fail. A check case that was never seen red may be a check that cannot
# fail (the fail-open class in the findings ledger), so a pass needs the report to show each case the
# pull request adds going red on a known-bad input, on a line of its own:
#   KB: <the case's message> -- RED <how: the input or edit that broke it, and the line it printed>
CASE_CALL = re.compile(r"^\s*(?:ok|expect|case)\(")
LITERAL = re.compile(r"""[rbuf]{0,2}(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")


def case_key(call: str) -> str:
    """The words that name a check case: its longest string literal, with any {...} of an f-string
    cut out, keeping the longest plain stretch. Empty if the call has no message."""
    best = ""
    for m in LITERAL.finditer(call):
        text = m.group(1) if m.group(1) is not None else (m.group(2) or "")
        for part in re.split(r"\{[^{}]*\}", text):
            if len(part.strip()) > len(best):
                best = part.strip()
    return best


def new_cases(files: list) -> list:
    """(file, line, key) for every check case a pull request adds: an added line in a .py file that
    calls ok(, expect( or case(, read up to three added lines on until its brackets close. A .py file
    with added lines but no patch from GitHub (too large) gives key None: unread is not checked."""
    out = []
    for f in files:
        name = f.get("filename", "")
        if not name.endswith(".py") or f.get("status") == "removed":
            continue
        patch = f.get("patch")
        if patch is None:
            if f.get("additions", 0):
                out.append((name, 0, None))
            continue
        added, n = [], 0
        for raw in patch.splitlines():
            if raw.startswith("@@"):
                n = int(re.search(r"\+(\d+)", raw).group(1))
                added.append(None)  # a hunk break ends a call
            elif raw.startswith("+"):
                added.append((n, raw[1:]))
                n += 1
            elif not raw.startswith("-"):
                added.append(None)
                n += 1
        for i, row in enumerate(added):
            if row is None or not CASE_CALL.match(row[1]):
                continue
            call = row[1]
            for nxt in added[i + 1:i + 4]:
                if nxt is None or call.count("(") <= call.count(")"):
                    break
                call += " " + nxt[1].strip()
            out.append((name, row[0], case_key(call) or f"{name}:{row[0]}"))
    return out


# What --kb-lines prints after each case. A line still holding it was never filled in, so it never counts.
NOT_RUN = "not run yet"


def unproven(cases: list, report: str) -> list:
    """The cases with no report line that starts 'KB:', names the case and says RED. A line --kb-lines
    printed and the verifier never filled in (it still says 'not run yet') does not count."""
    kb = [ln.strip().lstrip("-*> ").strip() for ln in report.splitlines()]
    kb = [ln for ln in kb if ln.startswith("KB:") and re.search(r"\bRED\b", ln) and NOT_RUN not in ln]
    return [(f, n, k) for f, n, k in cases if k is None or not any(k in ln for ln in kb)]


def kb_lines(cases: list) -> list:
    """The KB lines a verifier fills in, one per new case. Pasted unfilled, each is refused."""
    out = []
    for f, n, k in cases:
        if k is None:
            out.append(f"# {f}: GitHub sent no patch, so its cases can't be listed. Read the file at the "
                       "head commit; a pass is refused until GitHub sends the patch (missing means red).")
        else:
            out.append(f"KB: {k} -- {NOT_RUN} ({f}:{n}). Break this case on purpose, rerun its check, see it "
                       "fail, then replace this part with: RED <what you broke> <the line it printed>")
    return out


def kb_report(cases: list, report: str) -> int:
    """Dry run of the rule post() applies to a pass: 0 if every new case has a filled-in KB line."""
    missing = unproven(cases, report)
    if not missing:
        print(f"ok    all {len(cases)} new check case(s) have a KB line that says RED")
        return 0
    print(f"REFUSE  {len(missing)} of {len(cases)} new check case(s) have no filled-in KB line:")
    for f, n, k in missing[:20]:
        print(f"          {f}:{n}  " + (k if k is not None else "GitHub sent no patch (missing means red)"))
    return 1


def pr_files(repo: str, number: int) -> list:
    out, page = [], 1
    while True:
        got = api(f"/repos/{repo}/pulls/{number}/files?per_page=100&page={page}")
        out += got
        if len(got) < 100:
            return out
        page += 1


# ------------------------------------------------------------------ GitHub API

def api(path: str, method: str = "GET", body: dict | None = None):
    req = urllib.request.Request("https://api.github.com" + path, method=method,
                                 data=json.dumps(body).encode() if body else None, headers={
        "Authorization": "Bearer " + os.environ["GH_TOKEN"],
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "verifier-pass",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:  # say which call failed and what GitHub says it needs
        try:
            msg = json.loads(e.read() or b"{}").get("message", "")
        except Exception:
            msg = ""
        need = e.headers.get("X-Accepted-GitHub-Permissions", "") if e.headers is not None else ""
        raise RuntimeError(f"{method} {path.split('?')[0]}: HTTP {e.code} {msg}".rstrip()
                           + (f" (GitHub says this call needs: {need})" if need else "")) from None


def pr_state(repo: str, number: int) -> tuple:
    pr = api(f"/repos/{repo}/pulls/{number}")
    pr["_issue"] = api(f"/repos/{repo}/issues/{number}")  # holds GitHub's app stamp; the pulls record doesn't
    commits = api(f"/repos/{repo}/pulls/{number}/commits?per_page=100")
    statuses = api(f"/repos/{repo}/commits/{pr['head']['sha']}/statuses?per_page=100")
    allowed = allowed_verifiers(VERIFIERS.read_text())
    return pr, commits, statuses, allowed


def session_pr(pr: dict, issue: dict) -> tuple:
    """(ok, why): may the foundation badge verify this pull request? Only when a Claude
    session wrote it (GitHub's stamp, not a label or a claim in the text), it comes from
    this repository, and it is ready. Everything else is refused."""
    head_repo = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
    base_repo = ((pr.get("base") or {}).get("repo") or {}).get("full_name")
    who = acted_as(issue)
    if who != SESSION:
        return False, (f"written by {who or 'someone GitHub has no app record for'}, not a Claude session "
                       "(the badge verifies only Claude-session work; badge work is verified by a session)")
    if not head_repo or head_repo != base_repo:
        return False, f"comes from another repository ({head_repo or 'unknown'})"
    if pr.get("draft"):
        return False, "is a draft"
    if pr.get("state") != "open":
        return False, "is not open"
    return True, f"a Claude session's pull request, head {pr['head']['sha']}"


def check_session(repo: str, number: int) -> int:
    pr = api(f"/repos/{repo}/pulls/{number}")
    ok, why = session_pr(pr, api(f"/repos/{repo}/issues/{number}"))
    print(("ok    " if ok else "REFUSE  #%d " % number) + why)
    if ok:
        with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as fh:
            fh.write(f"sha={pr['head']['sha']}\n")
    return 0 if ok else 1


def check(repo: str, number: int) -> int:
    pr, commits, statuses, allowed = pr_state(repo, number)
    ok, why = valid_pass(statuses, pr["head"]["sha"], allowed, writers(pr, commits, pr["_issue"]))
    print(("ok    " if ok else "WAIT  ") + why)
    return 0 if ok else 1


def post(repo: str, number: int, sha: str, login: str, verdict: str, note: str,
         report: str = "", asked_by: str = "") -> int:
    pr, commits, _, allowed = pr_state(repo, number)
    head = pr["head"]["sha"]
    login = login.lower()
    wrote = writers(pr, commits, pr["_issue"])
    if not asked_by.strip():
        print("REFUSE  no record of who asked for this verdict, so it can't be shown they didn't write it "
              "(missing means red)")
        return 1
    if verdict not in VERDICTS:
        print(f"REFUSE  the verdict must be one of {', '.join(VERDICTS)}")
        return 1
    if verdict != "PASS" and not note.strip():
        print(f"REFUSE  {verdict} needs a note saying what was found")
        return 1
    if not sha or head[:len(sha)] != sha or len(sha) < 12:
        print(f"REFUSE  you reviewed {sha or 'no commit'}, but the head is now {head[:12]}: review the head again")
        return 1
    if login not in allowed:
        print(f"REFUSE  {login} is not in {VERIFIERS.relative_to(ROOT)}")
        return 1
    for who in (login, asked_by.lower()):
        if who and who in wrote:
            print(f"REFUSE  {who} wrote part of this pull request; a verifier must not have")
            if SESSION in wrote and who == OWNER:
                print("        A Claude session wrote it as dalaun, and every Claude session is dalaun on GitHub, "
                      "so a run asked for as dalaun can't show it is a different session. Run the workflow "
                      "'Verifier run (foundation badge)' instead: the badge verifies it under its own name.")
            return 1
    if head not in report:
        print(f"REFUSE  the report does not name the full head commit {head}: a gap does not count as a pass")
        return 1
    if VERDICTS[verdict] == "success":
        missing = unproven(new_cases(pr_files(repo, number)), report)
        if missing:
            print(f"REFUSE  {len(missing)} check case(s) this pull request adds have no known-bad red run in the "
                  "report. Add a line for each: 'KB: <the case's message> -- RED <the input or edit that broke "
                  "it>'. A case never seen red may be a check that cannot fail:")
            for f, n, k in missing[:20]:
                print(f"          {f}:{n}  " + (k if k is not None else "GitHub sent no patch, so its cases "
                                                 "could not be read (missing means red)"))
            return 1
        for name in GREEN_FIRST:
            runs = api(f"/repos/{repo}/commits/{head}/check-runs?check_name="
                       + urllib.parse.quote(name)).get("check_runs", [])
            if not any(r.get("conclusion") == "success" for r in runs):
                print(f"REFUSE  '{name}' has not passed on {head[:12]}: a pass comes after the checks")
                return 1
    desc = f"{verdict} {head[:12]} by {login}: {note or 'reran the checks, ran it, read the diff'}"[:140]
    api(f"/repos/{repo}/statuses/{head}", "POST",
        {"state": VERDICTS[verdict], "context": CONTEXT, "description": desc})
    print("posted  " + desc)
    try:
        api(f"/repos/{repo}/issues/{number}/comments", "POST",
            {"body": f"**{CONTEXT}: {verdict}** on `{head}` by {login}"
                     + (f", asked by {asked_by}" if asked_by else "") + "\n\n" + report})
    except RuntimeError as e:
        print(f"::error title=Report comment not posted::{e}. The verdict status above did post. "
              "If this is HTTP 403, the verifier app lacks a permission: on GitHub, Settings > Developer "
              "settings > GitHub Apps > dalaun-finchdagen-verifier > Permissions, set Pull requests to "
              "Read and write, save, then accept the update on the app's installation page.")
        return 1
    print("report  posted on the pull request")
    return 0


def who_merged(events: list) -> str:
    """Who pressed merge, from GitHub's own merge event and its app stamp (acted_as).
    '' when there is no merge event: can't tell, so it is not Dalaun (missing means red)."""
    merged = [e for e in events if e.get("event") == "merged"]
    return acted_as(merged[-1]) if merged else ""


def owner_merge(number: int, events: list) -> tuple:
    """(ok, why) for a pull request whose merged_by is dalaun."""
    who = who_merged(events)
    if who == OWNER:
        return True, f"PR #{number}: Dalaun merged it, his call"
    if who == SESSION:
        return False, (f"PR #{number}: a Claude session pressed merge as dalaun. Agents never press merge, "
                       "even with a pass: green agent work merges itself, everything else is Dalaun's")
    return False, (f"PR #{number}: merged as dalaun, but GitHub's merge record reads "
                   f"'{who or 'nothing'}', so it can't be shown Dalaun pressed it (missing means red)")


def carried_in(number: int, events: list, carriers: dict, head_in) -> tuple | None:
    """(ok, why) when GitHub marked this pull request merged only because its commits came in with
    another pull request's merge: no merge event of its own, a closing event on a merge commit that
    is in `carriers` ({merge commit: (that pull request's number, whether it passed on its own)}),
    and its head inside that merge commit (head_in). It counts exactly as well as that merge does.
    None when it isn't carried, so the missing merge record stays red."""
    if any(e.get("event") == "merged" for e in events):
        return None
    for e in events:
        sha = e.get("commit_id") or ""
        if e.get("event") != "closed" or sha not in carriers:
            continue
        carrier, ok = carriers[sha]
        if carrier == number or not head_in(sha):
            continue
        if ok:
            return True, (f"PR #{number}: no merge of its own; its commits came in with PR #{carrier}'s "
                          "merge, which passed")
        return False, (f"PR #{number}: its commits came in with PR #{carrier}'s merge, which did not pass")
    return None


def issue_events(repo: str, number: int) -> list:
    out, page = [], 1
    while True:
        got = api(f"/repos/{repo}/issues/{number}/events?per_page=100&page={page}")
        out += got
        if len(got) < 100:
            return out
        page += 1


def audit_one(repo: str, pr: dict) -> tuple:
    merger = ((pr.get("merged_by") or {}).get("login") or "").lower()
    if merger == OWNER:
        return owner_merge(pr["number"], issue_events(repo, pr["number"]))
    commits = api(f"/repos/{repo}/pulls/{pr['number']}/commits?per_page=100")
    statuses = api(f"/repos/{repo}/commits/{pr['head']['sha']}/statuses?per_page=100")
    allowed = allowed_verifiers(VERIFIERS.read_text())
    issue = api(f"/repos/{repo}/issues/{pr['number']}")
    ok, why = valid_pass(statuses, pr["head"]["sha"], allowed, writers(pr, commits, issue))
    return ok, f"PR #{pr['number']} merged by {merger}: {why}"


AUDIT_WORKFLOW = "lane-audit.yml"
OVERLAP = 3600  # seconds the next audit reaches back past the last good one


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def window_start(runs: list) -> tuple[str, str]:
    """(since, why) from the audit workflow's runs: the last successful audit less the overlap,
    or every merge on record when none has succeeded. A failed or missing run never narrows it."""
    good = sorted(r["created_at"] for r in runs if r.get("conclusion") == "success")
    if not good:
        return "1970-01-01T00:00:00Z", "no successful audit on record, so every merge"
    t = calendar.timegm(time.strptime(good[-1], "%Y-%m-%dT%H:%M:%SZ")) - OVERLAP
    return iso(t), f"since the last successful audit at {good[-1]}, less an hour"


FRESH_HOURS = 36  # the audit runs daily; a day and a half without a good one means it stopped


def audit_fresh(runs: list, now: float, hours: int = FRESH_HOURS) -> tuple[bool, str]:
    """A missing run is not green (Grokbot H6): red when the lane audit has not succeeded on main
    within the last `hours` (a disabled schedule, a broken workflow), or never has."""
    good = sorted(r["created_at"] for r in runs if r.get("conclusion") in ("success",))
    if not good:
        return False, "no successful lane audit on main on record, so merges are not being audited"
    age = (now - calendar.timegm(time.strptime(good[-1], "%Y-%m-%dT%H:%M:%SZ"))) / 3600
    if age > hours:
        return False, (f"the last successful lane audit on main was {age:.0f} hours ago ({good[-1]}), more than "
                       f"{hours}: the audit has stopped, so merges are not being audited")
    return True, f"the last successful lane audit on main was {age:.0f} hours ago ({good[-1]})"


def check_fresh(repo: str) -> int:
    runs = api(f"/repos/{repo}/actions/workflows/{AUDIT_WORKFLOW}/runs?branch=main&status=success&per_page=20")
    ok, why = audit_fresh(runs.get("workflow_runs", []), time.time())
    print(("ok    " if ok else "RED   ") + why)
    return 0 if ok else 1


def merged_since(fetch, since: str) -> list:
    """Every pull request into main merged at or after since. fetch(page) gives one page of closed
    pull requests, newest update first; pages are read until one ends before since."""
    out, page = [], 1
    while True:
        pulls = fetch(page)
        out += [p for p in pulls if p.get("merged_at") and p["merged_at"] >= since and p["base"]["ref"] == "main"]
        if len(pulls) < 100 or pulls[-1]["updated_at"] < since:
            return out
        page += 1


def audit_recent(repo: str, days: int | None) -> int:
    if days is None:
        runs = api(f"/repos/{repo}/actions/workflows/{AUDIT_WORKFLOW}/runs?branch=main&status=success&per_page=20")
        since, why = window_start(runs.get("workflow_runs", []))
    else:
        since, why = iso(time.time() - days * 86400), f"the last {days} days (by hand)"
    print(f"window: {why} ({since})")
    pulls = merged_since(lambda page: api(f"/repos/{repo}/pulls?state=closed&sort=updated&direction=desc"
                                          f"&per_page=100&page={page}"), since)
    full = [api(f"/repos/{repo}/pulls/{p['number']}") for p in pulls]
    results = [audit_one(repo, pr) for pr in full]
    # A pull request GitHub marked merged only because its commits came in with another one's merge
    # (L63): judge it by that merge. Carriers are pull requests with a merge of their own (a carried one shares its carrier's merge commit
    # and must not stand in for it).
    carriers = {pr.get("merge_commit_sha"): (pr["number"], ok)
                for pr, (ok, _) in zip(full, results)
                if pr.get("merge_commit_sha") and (pr.get("merged_by") or {}).get("login")}
    bad = 0
    for pr, (ok, why) in zip(full, results):
        if not ok and not ((pr.get("merged_by") or {}).get("login")):
            head_in = lambda sha, pr=pr: api(f"/repos/{repo}/compare/{pr['head']['sha']}...{sha}").get(
                "status") in ("ahead", "identical")
            got = carried_in(pr["number"], issue_events(repo, pr["number"]), carriers, head_in)
            if got:
                ok, why = got
        print(("pass  " if ok else "FAIL  ") + why)
        bad += not ok
    if bad:
        print(f"\n{bad} merge(s) without a valid verifier pass. Open a revert pull request for Dalaun "
              "for each, and tell him in one line.")
    else:
        print("every merge in the window was Dalaun's or carried a valid verifier pass")
    return 1 if bad else 0


# ------------------------------------------------------------------ selftest

def known_bad_selftest(ok) -> None:
    """Cases for the known-bad rule. ok() is selftest's own and counts each failure."""
    patch = "\n".join([
        "@@ -10,2 +10,7 @@ def selftest():",
        "     ok(True, \"an old case\")",
        "+    ok(score(x) == 3, \"three bad receipts give a score of three\")",
        "+    ok(not run(case_b),",
        "+       f\"case {name}: a late receipt fails substantiation\")",
        "+    expect(\"unreturned excess fails return-of-excess\", v(\"AP4\") == \"fail\")",
        "+    total = 4",
    ])
    files = [{"filename": "rehearsal/synthetic/declared_plan.py", "status": "modified", "patch": patch,
              "additions": 5},
             {"filename": "README.md", "status": "modified", "patch": "@@ -1 +1 @@\n+ok(\"not code\")"}]
    got = new_cases(files)
    keys = [k for _, _, k in got]
    ok(keys == ["three bad receipts give a score of three", ": a late receipt fails substantiation",
                "unreturned excess fails return-of-excess"],
       "known-bad: added ok/expect cases found, a call over two lines read whole, old and non-.py lines skipped")
    ok([n for _, n, _ in got] == [11, 12, 14], "known-bad: each case keeps its line number in the new file")
    full = "\n".join(["Head abc.", "- KB: three bad receipts give a score of three -- RED with the limit check off",
                      "KB: case B: a late receipt fails substantiation -- RED, receipt dated day 61",
                      "KB: unreturned excess fails return-of-excess -- RED with AP4 removed"])
    ok(unproven(got, full) == [], "known-bad: every new case has a KB line that says RED: pass allowed")
    ok(len(unproven(got, full.replace("-- RED with AP4", "-- green with AP4"))) == 1,
       "known-bad: a KB line that never says RED: refused")
    ok(len(unproven(got, "\n".join(full.splitlines()[:2]))) == 2, "known-bad: two cases with no KB line: refused")
    ok(len(unproven(got, full.replace("KB: three", "Tried three"))) == 1,
       "known-bad: the case named outside a KB line: refused")
    big = [{"filename": "rehearsal/synthetic/rehearsal_run.py", "status": "modified", "additions": 900}]
    ok(unproven(new_cases(big), full) == [("rehearsal/synthetic/rehearsal_run.py", 0, None)],
       "known-bad: a .py file GitHub sent no patch for: refused (missing means red)")
    ok(new_cases([{"filename": "x.py", "status": "modified", "patch": "@@ -1 +1,2 @@\n+ok(t)"}])
       == [("x.py", 1, "x.py:1")], "known-bad: a case with no message is named by file and line")
    ok(unproven([], "") == [], "known-bad: a pull request that adds no check case needs no KB line")
    # The verifier's own steps, end to end: print the lines, paste them unfilled, then fill them in.
    template = kb_lines(got)
    ok(len(template) == 3 and all(ln.startswith("KB: ") for ln in template),
       "kb-lines: one KB line printed per new case")
    pasted = "Head abc.\n" + "\n".join(template)
    ok(kb_report(got, pasted) == 1 and len(unproven(got, pasted)) == 3,
       "kb-lines: a report with the printed lines pasted but not filled in: refused")
    ok(len(unproven(got, pasted.replace(f"-- {NOT_RUN}", "-- RED " + NOT_RUN, 1))) == 3,
       "kb-lines: RED typed in front of the unfilled words still counts as not run")
    filled = "\n".join(ln.split(" -- ")[0] + " -- RED with its input broken, the check printed FAIL"
                       for ln in template)
    ok(kb_report(got, "Head abc.\n" + filled) == 0, "kb-lines: the same lines filled in with RED: pass allowed")
    ok(kb_lines(new_cases(big))[:1] == [kb_lines([(big[0]["filename"], 0, None)])[0]]
       and kb_report(new_cases(big), filled) == 1,
       "kb-lines: a file GitHub sent no patch for prints a warning, not a fillable line, and stays refused")



def selftest() -> int:
    fails = 0

    def ok(cond, msg):
        nonlocal fails
        print(("ok    " if cond else "FAIL  ") + msg)
        fails += not cond

    head = "abcdef1234567890" * 2
    allowed = allowed_verifiers("dalaun-northstar-grokbot[bot]\nCopilot\n# comment\n")
    pr = {"user": {"login": "dalaun-finchdagen-claude[bot]"}}
    commits = [{"author": {"login": "dalaun-finchdagen-claude[bot]"}, "committer": {"login": "web-flow"}}]
    wrote = writers(pr, commits)

    def st(login, state="success", desc=None, ctx=CONTEXT):
        return {"context": ctx, "state": state, "creator": {"login": login},
                "description": desc if desc is not None else f"PASS {head[:12]} by {login}: ok"}

    g = "dalaun-northstar-grokbot[bot]"
    ok(valid_pass([st(g)], head, allowed, wrote)[0], "a listed non-author verifier on the head: pass")
    ok(not valid_pass([], head, allowed, wrote)[0], "no status: wait")
    ok(not valid_pass([st("copilot")], head, allowed, wrote)[0], "Copilot never counts, even if listed")
    ok("copilot" not in allowed, "Copilot is dropped from the verifier list")
    ok(not valid_pass([st("dalaun-finchdagen-claude[bot]")], head,
                      allowed | {"dalaun-finchdagen-claude[bot]"}, wrote)[0], "the author verifying itself: wait")
    ok(not valid_pass([st("someone-else[bot]")], head, allowed, wrote)[0], "an unlisted verifier: wait")
    ok(not valid_pass([st(g, desc="PASS 000000000000 by x: ok")], head, allowed, wrote)[0],
       "a pass naming another commit: wait")
    ok(valid_pass([st(g, desc=f"PASS+NOTES {head[:12]} by {g}: rename a column")], head, allowed, wrote)[0],
       "PASS+NOTES merges: the notes don't block")
    ok(not valid_pass([st(g, state="failure", desc=f"FAIL {head[:12]} by {g}: ledger row wrong")],
                      head, allowed, wrote)[0], "FAIL: wait")
    ok(not valid_pass([st(g, desc=f"pass {head[:12]} by {g}: ok")], head, allowed, wrote)[0],
       "no verdict word: wait")
    ok(not valid_pass([st(g, desc=f"PASS by {g}: looked at {head[:12]}")], head, allowed, wrote)[0],
       "the commit must come right after the verdict, not just anywhere")
    ok(not valid_pass([st(g, state="failure"), st(g)], head, allowed, wrote)[0],
       "the newest status is a failure: wait (only the newest counts)")
    ok(valid_pass([st(g), st(g, state="failure")], head, allowed, wrote)[0],
       "a pass after an earlier failure: pass")
    ok(valid_pass([st("x", ctx="other"), st(g)], head, allowed, wrote)[0], "other contexts are ignored")
    co = [{"author": {"login": g}, "committer": {"login": "web-flow"}}]
    ok(not valid_pass([st(g)], head, allowed, writers(pr, co))[0], "a verifier that wrote a commit: wait")
    real = allowed_verifiers(VERIFIERS.read_text())
    ok(bool(real), "the real verifiers list names at least one verifier")
    ok(not (real & WRITER_BADGES), "no badge that writes pull requests is in the real verifiers list")
    ok(all(v.endswith("[bot]") for v in real), "every real verifier is an app, not a person's account")
    known_bad_selftest(ok)  # ok() counts each failure itself; "fails += f(ok)" would drop them

    # The audit's window: missing means red, so a missed audit widens the next one.
    runs = [{"created_at": "2026-11-29T21:27:12Z", "conclusion": "success"},
            {"created_at": "2026-11-30T21:00:00Z", "conclusion": "failure"}]
    ok(window_start(runs)[0] == "2026-11-29T20:27:12Z",
       "the window starts at the last successful audit less an hour, not at a failed one")
    ok(window_start([])[0] == "1970-01-01T00:00:00Z", "no successful audit on record: every merge is audited")
    ok(window_start([{"created_at": "2026-11-20T00:00:00Z", "conclusion": "success"}])[0] < "2026-11-28",
       "two missed days: the window still reaches back to the last good audit")
    pr = lambda n, merged, updated: {"number": n, "merged_at": merged, "updated_at": updated,  # noqa: E731
                                     "base": {"ref": "main"}}
    page1 = [pr(i, "2026-11-30T10:00:00Z", "2026-11-30T10:00:00Z") for i in range(100)]
    page2 = [pr(200, "2026-11-29T22:00:00Z", "2026-11-29T22:00:00Z"), pr(201, None, "2026-11-29T21:00:00Z"),
             pr(202, "2026-11-01T00:00:00Z", "2026-11-01T00:00:00Z")]
    got = merged_since(lambda page: [page1, page2][page - 1], "2026-11-29T20:27:12Z")
    ok(len(got) == 101 and got[-1]["number"] == 200,
       "more than one page of merges in the window: every page is read, nothing before the window")
    # A missing run is not green (H6): the lane audit itself must have run lately.
    now = calendar.timegm(time.strptime("2026-12-01T12:00:00Z", "%Y-%m-%dT%H:%M:%SZ"))
    ok(audit_fresh([{"created_at": "2026-12-01T00:00:00Z", "conclusion": "success"}], now)[0],
       "a lane audit 12 hours ago: fresh")
    ok(not audit_fresh([{"created_at": "2026-11-29T23:00:00Z", "conclusion": "success"}], now)[0],
       "the last good lane audit 37 hours ago: red (the audit stopped)")
    ok(not audit_fresh([{"created_at": "2026-12-01T11:00:00Z", "conclusion": "failure"}], now)[0],
       "only a failed lane audit lately: red")
    ok(not audit_fresh([], now)[0], "no lane audit on record: red")
    identity_selftest(ok)
    print(f"\n{fails} failed")
    return 1 if fails else 0


def identity_selftest(ok) -> None:
    """Who acted, from GitHub's stamp. Every known-bad case here is a pull request, merge or
    claim that must NOT read as a Claude session or as Dalaun. ok() is selftest's own."""
    # L63: a pull request carried into main by another's merge.
    closed_on = lambda sha: [{"event": "closed", "commit_id": sha, "actor": {"login": "dalaun"},
                              "performed_via_github_app": None}]
    yes, no = (lambda sha: True), (lambda sha: False)
    got = carried_in(128, closed_on("m129"), {"m129": (129, True)}, yes)
    ok(bool(got) and got[0], "carried: no merge of its own, commits came in with a merge that passed: pass")
    got = carried_in(128, closed_on("m129"), {"m129": (129, False)}, yes)
    ok(bool(got) and not got[0], "carried by a merge that did not pass: red")
    ok(carried_in(128, closed_on("m129"), {"m129": (129, True)}, no) is None,
       "carried claim whose head is not inside that merge: not carried (stays red)")
    ok(carried_in(128, closed_on("mx"), {"m129": (129, True)}, yes) is None,
       "closed on a commit that is no other pull request's merge: not carried (stays red)")
    ok(carried_in(128, closed_on("m129") + [{"event": "merged", "commit_id": "m129"}],
                  {"m129": (129, True)}, yes) is None,
       "a pull request with its own merge event is judged by that merge, not as carried")
    ok(carried_in(129, closed_on("m129"), {"m129": (129, True)}, yes) is None,
       "a merge can't carry itself")
    claude = {"id": CLAUDE_APP_ID, "slug": "claude", "owner": {"login": "anthropics"}}
    look_alike = {"id": 99, "slug": "claude", "owner": {"login": "someone"}}
    same = {"head": {"repo": {"full_name": "o/r"}, "sha": "a" * 40}, "base": {"repo": {"full_name": "o/r"}},
            "draft": False, "state": "open"}
    session = {"user": {"login": "dalaun"}, "performed_via_github_app": claude}
    him = {"user": {"login": "dalaun"}, "performed_via_github_app": None}
    # Real records, as GitHub returned them on 2026-12-01 (trimmed): PR 113's issue, PR 122's merge.
    ok(acted_as(session) == SESSION, "real shape of PR 113 (dalaun + Claude app stamp): a Claude session")
    ok(acted_as(him) == OWNER, "dalaun with no app stamp (his phone or the website): Dalaun")
    ok(acted_as({"user": {"login": "dalaun"}}) == "",
       "dalaun with the stamp field missing altogether: can't tell, not Dalaun")
    ok(acted_as({"user": {"login": "dalaun"}, "performed_via_github_app": look_alike}) == "app:claude",
       "an app that only shares the name 'claude': not a Claude session (matched by id)")
    ok(acted_as({"user": {"login": "stranger"}, "performed_via_github_app": claude}) == "stranger",
       "a stranger's own Claude session: the stranger, never a Claude session of Dalaun's")
    ok(acted_as({"user": {"login": "dalaun-finchdagen-claude[bot]"},
                 "performed_via_github_app": None}) == "dalaun-finchdagen-claude[bot]", "the badge: the badge")
    # Who may the badge verify? Only a Claude session's own ready pull request from this repo.
    ok(session_pr(same, session)[0], "a Claude session's ready pull request: the badge may verify it")
    ok(not session_pr(same, him)[0], "Dalaun's own pull request: refused")
    labelled = {**him, "labels": [{"name": "agent"}], "body": "Agent work.\n\nAgent-Session: claude"}
    ok(not session_pr(same, labelled)[0],
       "known-bad: a pull request that CLAIMS agent work (label, trailer, text) without GitHub's stamp: refused")
    ok(not session_pr(same, {"user": {"login": "dalaun"}})[0], "no stamp field at all: refused")
    ok(not session_pr(same, {"user": {"login": "stranger"}, "performed_via_github_app": claude})[0],
       "a stranger's Claude session: refused")
    fork = {**same, "head": {"repo": {"full_name": "stranger/r"}, "sha": "a" * 40}}
    ok(not session_pr(fork, session)[0], "a Claude-stamped pull request from a fork: refused")
    ok(not session_pr({**same, "draft": True}, session)[0], "a draft: refused")
    ok(not session_pr({**same, "state": "closed"}, session)[0], "a closed pull request: refused")
    # Writers: a session's pull request is the session's, so a run asked for as dalaun stays refused,
    # and the badge (which wrote none of it) may ask.
    wrote = writers({"user": {"login": "dalaun"}}, [{"author": {"login": "claude"}, "committer": {"login": "claude"}}],
                    session)
    ok(SESSION in wrote and OWNER in wrote, "a session's pull request: written by the session and by dalaun")
    ok("dalaun-finchdagen-claude[bot]" not in wrote, "the foundation badge wrote none of it, so it may verify it")
    # Merges: Dalaun pressing merge is his call; a session pressing it never is.
    merged = lambda actor, app: [{"event": "ready_for_review", "actor": {"login": "dalaun"},
                                  "performed_via_github_app": None},
                                 {"event": "merged", "actor": {"login": actor}, "performed_via_github_app": app}]
    ok(owner_merge(122, merged("dalaun", None))[0], "real shape of PR 122's merge (dalaun, no stamp): his call")
    ok(not owner_merge(1, merged("dalaun", claude))[0],
       "known-bad: a Claude session pressing merge as dalaun: red, even with a pass")
    ok(not owner_merge(1, merged("dalaun", look_alike))[0], "a merge pressed through another app: red")
    ok(not owner_merge(1, [{"event": "closed", "actor": {"login": "dalaun"}, "performed_via_github_app": None}])[0],
       "no merge event on record: red (can't tell who pressed merge)")
    ok(not owner_merge(1, [{"event": "merged", "actor": {"login": "dalaun"}}])[0],
       "a merge event with the stamp field missing: red")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "dalaun/Finch-Dagen-Foundation"))
    ap.add_argument("--pr", type=int)
    ap.add_argument("--sha")
    ap.add_argument("--as", dest="login")
    ap.add_argument("--verdict", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--report", help="file with the verifier's full report (required to post)")
    ap.add_argument("--asked-by", default="", help="the login that dispatched the verifier run")
    ap.add_argument("--post", action="store_true")
    ap.add_argument("--kb-lines", action="store_true",
                    help="print the KB lines this pull request needs, for the verifier to fill in")
    ap.add_argument("--kb-check", action="store_true",
                    help="with --report: say whether the report's KB lines would let a pass through (posts nothing)")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--session-pr", action="store_true",
                    help="exit 0 only for a Claude session's ready pull request from this repository")
    ap.add_argument("--audit-recent", action="store_true")
    ap.add_argument("--days", type=int, default=None)
    ap.add_argument("--since-last-success", action="store_true",
                    help="audit every merge since the last successful audit (the default when --days is not given)")
    ap.add_argument("--audit-fresh", action="store_true",
                    help="red when the lane audit has not succeeded on main in the last 36 hours")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.audit_fresh:
        return check_fresh(a.repo)
    if a.audit_recent:
        return audit_recent(a.repo, a.days)
    if a.check:
        return check(a.repo, a.pr)
    if a.session_pr:
        return check_session(a.repo, a.pr)
    if a.kb_lines:
        print("\n".join(kb_lines(new_cases(pr_files(a.repo, a.pr)))) or "# this pull request adds no check case")
        return 0
    if a.kb_check:
        if not a.report:
            print("REFUSE  --kb-check needs --report <file> (missing means red)")
            return 1
        return kb_report(new_cases(pr_files(a.repo, a.pr)), Path(a.report).read_text())
    if a.post:
        report = Path(a.report).read_text() if a.report else ""
        return post(a.repo, a.pr, a.sha or "", a.login or "", a.verdict.upper(), a.note, report, a.asked_by)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
