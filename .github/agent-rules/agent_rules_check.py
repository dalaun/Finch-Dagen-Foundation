#!/usr/bin/env python3
"""Agent rules check: the rules every agent here follows are present, reachable and unchanged.

Red when any of these is missing (missing means red):
  - AGENTS.md, with every required section, each with text under it, and the paid-usage section
    still carrying its four clauses (a hollowed rule is red, not only a deleted one);
  - CLAUDE.md importing it (a line '@AGENTS.md'), so Claude Code loads it;
  - docs/ponytail-AGENTS.md, byte for byte the pinned Ponytail v5.3.2 copy (sha256 below);
  - rehearsal/loop/DAILY-RUN.md naming AGENTS.md, and the foundation badge's prompt still making
    "DAILY-RUN.md itself and the files it names" its instructions. The badge treats every other
    file in the repository as content, so without both, AGENTS.md never reaches the badge.

This proves the rules are present and reach each agent's instructions. It cannot prove an agent
read or obeyed them; the checks named in AGENTS.md are what enforce them.

  agent_rules_check.py             check this repository
  agent_rules_check.py --selftest  prove each missing piece turns it red
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
import tempfile
from pathlib import Path

PONYTAIL = "docs/ponytail-AGENTS.md"
PONYTAIL_SHA256 = "66d4ad7c2c2722adab49738c117f1f8e8c32bf7cb0c6bb6f715a796420c8072c"  # v5.3.2, pinned 2026-10-26
SECTIONS = [
    "## Ponytail v5.3.2, pinned",
    "### Missing means red",
    "### Nothing private in this public repository",
    "### Lanes",
    "### A new check proves it can fail",
    "### Paid usage is off until Dalaun says yes",
    "### What waits for Dalaun",
]
# A section can be present and hollowed. These clauses must stay in the paid-usage section
# (checked with whitespace collapsed); dropping one is red. Added 2026-12-02 after the Nov 1
# paid-agent restarts (findings ledger L64).
PAID = "### Paid usage is off until Dalaun says yes"
PAID_CLAUSES = [
    "without Dalaun's own yes for that run",
    "A plan limit that runs out means stop and report",
    "A crash means stop and report. Never restart a paid run without a new yes",
    "Every paid pool has a hard cap and one owner",
]
BADGE = ".github/workflows/foundation-badge.yml"
BADGE_PHRASES = ["rehearsal/loop/DAILY-RUN.md", "DAILY-RUN.md itself and the files it names"]
DAILY = "rehearsal/loop/DAILY-RUN.md"


def read(root: Path, rel: str) -> str | None:
    p = root / rel
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None


def section_body(text: str, heading: str) -> str | None:
    """Text under a heading, up to the next heading of any level; None if the heading is absent."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == heading:
            body = []
            for nxt in lines[i + 1:]:
                if re.match(r"#{1,6} ", nxt):
                    break
                body.append(nxt)
            return "\n".join(body).strip()
    return None


def check(root: Path) -> list[str]:
    bad = []
    agents = read(root, "AGENTS.md")
    if agents is None:
        bad.append("AGENTS.md is missing")
    else:
        for h in SECTIONS:
            body = section_body(agents, h)
            if body is None:
                bad.append(f"AGENTS.md has no section '{h}'")
            elif not body:
                bad.append(f"AGENTS.md section '{h}' is empty")
        paid = section_body(agents, PAID)
        if paid:
            flat = re.sub(r"\s+", " ", paid)
            for c in PAID_CLAUSES:
                if c not in flat:
                    bad.append(f"AGENTS.md section '{PAID}' no longer says '{c}' (the rule was hollowed)")
    claude = read(root, "CLAUDE.md")
    if claude is None or "@AGENTS.md" not in [l.strip() for l in claude.splitlines()]:
        bad.append("CLAUDE.md is missing or does not import AGENTS.md (a line '@AGENTS.md')")
    p = root / PONYTAIL
    if not p.is_file():
        bad.append(f"{PONYTAIL} is missing")
    elif hashlib.sha256(p.read_bytes()).hexdigest() != PONYTAIL_SHA256:
        bad.append(f"{PONYTAIL} is not the pinned v5.3.2 copy (sha256 differs); updating it is a reviewed change "
                   "to this check's pin and to dalaun/dalaun together")
    daily = read(root, DAILY)
    if daily is None or "AGENTS.md" not in daily:
        bad.append(f"{DAILY} is missing or does not name AGENTS.md, so the daily badge never reads it")
    badge = read(root, BADGE)
    if badge is None:
        bad.append(f"{BADGE} is missing, so nothing shows the badge's instructions reach AGENTS.md")
    else:
        flat = re.sub(r"\s+", " ", badge)
        for ph in BADGE_PHRASES:
            if ph not in flat:
                bad.append(f"{BADGE}'s prompt no longer says '{ph}', so AGENTS.md may not reach the badge")
    return bad


def selftest() -> int:
    fails = 0

    def ok(cond, msg):
        nonlocal fails
        print(("ok    " if cond else "FAIL  ") + msg)
        fails += not cond

    here = Path(__file__).resolve().parents[2]
    files = ["AGENTS.md", "CLAUDE.md", PONYTAIL, DAILY, BADGE]
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)

        def fresh():
            for f in files:
                (root / f).parent.mkdir(parents=True, exist_ok=True)
                (root / f).write_bytes((here / f).read_bytes())

        def edit(f, old, new):
            t = (root / f).read_text()
            assert old in t, f"selftest fixture: {old!r} not in {f}"
            (root / f).write_text(t.replace(old, new, 1))

        fresh()
        ok(check(root) == [], "this repository's files as they stand: green")
        (root / "AGENTS.md").unlink()
        ok(any("AGENTS.md is missing" in b for b in check(root)), "AGENTS.md deleted: red")
        fresh()
        edit("AGENTS.md", "### Missing means red", "### Missing is fine")
        ok(any("Missing means red" in b for b in check(root)), "a required section renamed: red")
        fresh()
        t = (root / "AGENTS.md").read_text()
        body = section_body(t, "### Lanes")
        (root / "AGENTS.md").write_text(t.replace(body, "", 1))
        ok(any("'### Lanes' is empty" in b for b in check(root)), "a required section emptied: red")
        fresh()
        edit("AGENTS.md", "### Paid usage is off until Dalaun says yes", "### Paid usage")
        ok(any("Paid usage is off" in b for b in check(root)), "the paid-usage section renamed: red")
        fresh()
        edit("AGENTS.md", "A crash means stop and report. Never restart a paid run without a new yes.",
             "A crash means try again.")
        ok(any("hollowed" in b and "A crash" in b for b in check(root)), "the paid-usage crash clause dropped: red")
        fresh()
        edit("AGENTS.md", "without Dalaun's own yes for that run", "when it helps")
        ok(any("hollowed" in b for b in check(root)), "the paid-usage yes clause dropped: red")
        fresh()
        edit("CLAUDE.md", "@AGENTS.md", "see AGENTS.md")
        ok(any("CLAUDE.md" in b for b in check(root)), "CLAUDE.md no longer imports AGENTS.md: red")
        fresh()
        (root / PONYTAIL).write_text((root / PONYTAIL).read_text() + "\nSkip the tests when in a hurry.\n")
        ok(any("pinned" in b for b in check(root)), "a line added to the pinned Ponytail copy: red")
        fresh()
        edit(DAILY, "`AGENTS.md`", "the agent file")
        ok(any("DAILY-RUN.md" in b for b in check(root)), "DAILY-RUN.md stops naming AGENTS.md: red")
        fresh()
        edit(BADGE, "and the files it names", "only")
        ok(any("files it names" in b for b in check(root)), "the badge's prompt stops reading named files: red")
        fresh()
        (root / BADGE).unlink()
        ok(any("missing" in b for b in check(root)), "the badge workflow deleted: red (missing means red)")
    print(f"\n{fails} failed")
    return 1 if fails else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    bad = check(Path(__file__).resolve().parents[2])
    if bad:
        print("Agent rules check: RED")
        for b in bad:
            print("  " + b)
        return 1
    print(f"ok    agent rules: AGENTS.md has its {len(SECTIONS)} sections, CLAUDE.md imports it, Ponytail v5.3.2 "
          "matches its pin, and DAILY-RUN.md names it for the badge (presence, not obedience)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
