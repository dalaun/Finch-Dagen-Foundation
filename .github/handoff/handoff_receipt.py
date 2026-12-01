#!/usr/bin/env python3
"""Hand-off receipt: a verification hand-off counts only once the receiver says it has it.

Rule: RULE-missing-means-red, applied to hand-offs. A ticket filed is an input
like any other: PRESENT (a ticket exists for this exact head), FRESH (the ACK
names this head and comes after the ticket), SPECIFIC (from the receiver's own
login, naming the ticket), RAN (a sweep that didn't run leaves a pending status
whose due time has passed, which readers must treat as red).

Status posted on the PR head: context "Grokbot receipt".
  pending  ticket filed, no ACK yet, due time not passed
  success  receiver ACKed this ticket for this head
  failure  no ticket for this head, or no ACK by the due time

Run:  python3 handoff_receipt.py --selftest
      python3 handoff_receipt.py --sweep   (in CI, needs GITHUB_TOKEN, GITHUB_REPOSITORY)
"""
import json, os, re, sys, urllib.request
from datetime import datetime, timedelta, timezone

LABEL = "verify:grokbot"
CONTEXT = "Grokbot receipt"
RECEIVER = "dalaun-northstar-grokbot[bot]"   # the badge; an ACK from any other login never counts
DUE_HOURS = 2                                 # event-driven pickup; set to 16 while Grokbot only polls twice a day


def ticket_title(pr, sha):
    return f"GROKBOT TICKET T-PR{pr}-{sha[:7]}: verify #{pr} at {sha[:7]}"


def decide(head_sha, ticket, comments, now, receiver=RECEIVER, due_hours=DUE_HOURS):
    """Pure decision. ticket: {"title", "created_at"} or None. comments: [{"login","body","created_at"}]."""
    if not head_sha:
        return "failure", "no head commit read: can't vouch for anything"
    if ticket is None:
        return "failure", f"no Grokbot ticket for head {head_sha[:7]}"
    if ticket.get("title") != ticket_title(ticket.get("pr"), head_sha):
        return "failure", f"ticket is for another head, not {head_sha[:7]}"
    asked = ticket.get("created_at")
    if asked is None:
        return "failure", "ticket has no time: can't tell if an ACK is fresh"
    tid = ticket["title"].split(":")[0].replace("GROKBOT TICKET ", "")
    want = re.compile(rf"\bACK\s+{re.escape(tid)}\s+{head_sha[:7]}", re.I)
    for c in comments:
        if c["login"] == receiver and c["created_at"] >= asked and want.search(c["body"] or ""):
            return "success", f"Grokbot ACKed {tid} at {c['created_at']:%H:%M} UTC"
    due = asked + timedelta(hours=due_hours)
    if now > due:
        return "failure", f"no ACK from Grokbot by {due:%b %d %H:%M} UTC"
    return "pending", f"waiting for Grokbot's ACK, due {due:%b %d %H:%M} UTC"


def selftest():
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    sha, old = "a" * 40, "b" * 40
    tk = {"pr": 7, "title": ticket_title(7, sha), "created_at": t0}
    tid = f"T-PR7-{sha[:7]}"
    good = {"login": RECEIVER, "body": f"ACK {tid} {sha[:7]}", "created_at": t0 + timedelta(minutes=5)}
    cases = [
        # (name, args, expected state)
        ("ACK from receiver for this head and ticket", (sha, tk, [good], t0 + timedelta(hours=1)), "success"),
        ("R1 no ticket at all", (sha, None, [], t0), "failure"),
        ("R1 no head read", ("", tk, [good], t0), "failure"),
        ("R1 ticket with no time", (sha, dict(tk, created_at=None), [good], t0), "failure"),
        ("R1 no ACK, still before due", (sha, tk, [], t0 + timedelta(minutes=30)), "pending"),
        ("R1 no ACK, past due", (sha, tk, [], t0 + timedelta(hours=3)), "failure"),
        ("R2 ticket filed for an older head", (sha, dict(tk, title=ticket_title(7, old)), [good], t0), "failure"),
        ("R2 ACK names an older head", (sha, tk, [dict(good, body=f"ACK {tid} {old[:7]}")], t0 + timedelta(hours=1)), "pending"),
        ("R2 ACK written before the ticket", (sha, tk, [dict(good, created_at=t0 - timedelta(minutes=1))], t0 + timedelta(hours=1)), "pending"),
        ("R3 ACK from the owner's account, not the badge", (sha, tk, [dict(good, login="dalaun")], t0 + timedelta(hours=1)), "pending"),
        ("R3 ACK from another bot", (sha, tk, [dict(good, login="copilot-pull-request-reviewer[bot]")], t0 + timedelta(hours=1)), "pending"),
        ("R3 a comment that only says thanks", (sha, tk, [dict(good, body="on it, thanks")], t0 + timedelta(hours=1)), "pending"),
        ("R3 ACK for another ticket", (sha, tk, [dict(good, body=f"ACK T-PR8-{sha[:7]} {sha[:7]}")], t0 + timedelta(hours=1)), "pending"),
        ("R4 sweep didn't run: past-due pending is read as red by readers (see is_red)", None, None),
    ]
    failed = 0
    for name, args, want in cases:
        if args is None:
            got_red = is_red("pending", f"due {t0:%b %d %H:%M} UTC", t0 + timedelta(hours=3))
            ok = got_red is True
        else:
            got, _ = decide(*args)
            ok = got == want
        failed += not ok
        print(("ok    " if ok else "FAIL  ") + name)
    print(f"{failed} failed")
    return failed == 0


def is_red(state, description, now):
    """How any reader (thread, scorecard, gate) must read the status. A pending whose due time
    has passed is red even if no sweep ran to flip it (R4). A missing status is red."""
    if state is None:
        return True
    if state in ("failure", "error"):
        return True
    m = re.search(r"due (\w{3} \d{2} \d{2}:\d{2}) UTC", description or "")
    if state == "pending" and m:
        due = datetime.strptime(f"{now.year} {m.group(1)}", "%Y %b %d %H:%M").replace(tzinfo=timezone.utc)
        return now > due
    return state != "success"


# ---- GitHub plumbing (sweep). Every read failure is red, never skipped. ----
def gh(path, method="GET", data=None):
    req = urllib.request.Request(f"https://api.github.com/{path}", method=method,
                                 data=json.dumps(data).encode() if data else None,
                                 headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def sweep():
    repo = os.environ["GITHUB_REPOSITORY"]
    now = datetime.now(timezone.utc)
    prs = gh(f"repos/{repo}/pulls?state=open&per_page=100")
    for pr in prs:
        if LABEL not in [l["name"] for l in pr["labels"]]:
            continue
        n, sha = pr["number"], pr["head"]["sha"]
        title = ticket_title(n, sha)
        found = gh(f"search/issues?q={urllib.parse.quote(f'repo:{repo} is:issue in:title {title.split(':')[0]}')}")
        ticket = next((i for i in found.get("items", []) if i["title"] == title), None)
        if ticket is None and os.environ.get("FILE_TICKETS") == "1":
            ticket = gh(f"repos/{repo}/issues", "POST", {"title": title, "body":
                f"Verify #{n} at {sha}. Reply here with exactly:\n\nACK T-PR{n}-{sha[:7]} {sha[:7]}\n\nthen do the work. "
                f"Until you ACK, the PR shows '{CONTEXT}' as pending, and red after {DUE_HOURS} h."})
        comments, t = [], None
        if ticket:
            t = {"pr": n, "title": ticket["title"], "created_at": ts(ticket["created_at"])}
            comments = [{"login": c["user"]["login"], "body": c["body"], "created_at": ts(c["created_at"])}
                        for c in gh(f"repos/{repo}/issues/{ticket['number']}/comments?per_page=100")]
        state, desc = decide(sha, t, comments, now)
        gh(f"repos/{repo}/statuses/{sha}", "POST", {"state": state, "context": CONTEXT, "description": desc[:140]})
        print(f"#{n} {sha[:7]}: {state}: {desc}")


if __name__ == "__main__":
    import urllib.parse  # noqa: E402
    if "--selftest" in sys.argv:
        sys.exit(0 if selftest() else 1)
    if "--sweep" in sys.argv:
        sweep()
        sys.exit(0)
    print(__doc__)
    sys.exit(2)
