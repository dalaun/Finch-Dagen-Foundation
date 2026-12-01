#!/usr/bin/env python3
"""Team-score gate: a pull request may not lower a team score, even when its own checks pass.

A pull request is graded on the team's result, not only on its own checks. This
script measures every team score twice, on main (before) and on main with the
pull request merged in (after), and goes red if any score went down.

Team scores (each is computed by a grader that already exists; none is new):
  packet     tests/rehearsal/packet_scorecard.py: which of PK1..PK7 pass, how many pass,
             how many counsel questions are traced, how many top-tier questions are traced
  scorecard  rehearsal/synthetic/scorecard.py: which of SC1..SC7 pass, how many pass
  known-bad  .github/mutation/checks.json: how many known-bad cases each check has
  selftest   every self-test listed in checks.json: how many of its cases pass

The graders always come from main, so a pull request cannot loosen a grader to keep
its score. The engine (synthetic_year.py, rehearsal_run.py) and the self-tests come
from each side, because they are what is being scored. Quotes are not re-read here
(PK3 needs the network); keystone already re-reads every quote on every pull request.

An intended drop can pass only with the owner's OK: the workflow passes --override-body
only when the owner applied the label team-score-drop-ok after the latest push, and the
pull request body must then hold a line "Team score drop: <reason>". Anything the gate
cannot measure is red, with or without an OK.

  python3 .github/team-score/team_score.py --before MAIN_DIR --after PR_DIR [--override-body FILE]
  python3 .github/team-score/team_score.py --selftest
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SELF_ID = "team-score"
OVERRIDE_RE = re.compile(r"^\s*team score drop:\s*(\S.*?)\s*$", re.I | re.M)
# The self-test measures two light self-tests only; the gate itself measures all of them.
# Running every self-test three times here slowed the mutation guard's other checks past their timeout.
SELFTEST_SAMPLE = {"transition-twin", "rehearsal-selftest"}
OK_LINE = re.compile(r"^\s*ok\b", re.M)
PASS_LINE = re.compile(r"^PASS ((?:PK|SC)\d+)\b", re.M)
PACKET_LINE = re.compile(r"^Packet: (\d+) of \d+ pass; traced (\d+) of \d+ \(top tier (\d+) of \d+", re.M)
SCORECARD_LINE = re.compile(r"^Scorecard: (\d+) of \d+ pass", re.M)


class Unmeasured(Exception):
    pass


def run(cmd, cwd, timeout=900, shell=False):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, shell=shell)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"
    return r.returncode, r.stdout + r.stderr


# ------------------------------------------------------------------ measure

def engine_results(tree: Path, scratch: Path) -> Path:
    """The tree's own engine on its own synthetic year."""
    syn = tree / "rehearsal" / "synthetic"
    ledgers, results = scratch / "ledgers", scratch / "results.json"
    code, out = run([sys.executable, str(syn / "synthetic_year.py"), "--out", str(ledgers)], tree)
    if code:
        raise Unmeasured(f"synthetic_year.py failed (exit {code}): {out.strip()[-300:]}")
    code, out = run([sys.executable, str(syn / "rehearsal_run.py"), "--ledgers", str(ledgers),
                     "--json", str(results)], tree)
    if code or not results.exists():
        raise Unmeasured(f"rehearsal_run.py failed (exit {code}): {out.strip()[-300:]}")
    return results


def packet(tree: Path, grader: Path, results: Path) -> dict:
    code, out = run([sys.executable, str(grader / "tests" / "rehearsal" / "packet_scorecard.py"),
                     "--root", str(tree), "--results", str(results)], tree)
    m = PACKET_LINE.search(out)
    if code or not m:
        raise Unmeasured(f"packet_scorecard.py gave no score (exit {code}): {out.strip()[-300:]}")
    return {"packet criteria": {c for c in PASS_LINE.findall(out) if c.startswith("PK")},
            "packet passing": int(m[1]), "packet traced": int(m[2]), "packet top tier traced": int(m[3])}


def scorecard(tree: Path, grader: Path, results: Path) -> dict:
    syn = tree / "rehearsal" / "synthetic"
    code, out = run([sys.executable, str(grader / "rehearsal" / "synthetic" / "scorecard.py"),
                     "--results", str(results), "--stack", str(syn / "stack.json"),
                     "--routes-file", str(syn / "grantor-routes.json"),
                     "--next-moves", str(tree / "rehearsal" / "loop" / "NEXT-MOVES.md"),
                     "--counsel-queue", str(syn / "counsel-queue.md"),
                     "--benchmarks", str(syn / "benchmarks-tax.json"),
                     "--scorecard-md", str(syn / "SCORECARD.md")], tree)
    m = SCORECARD_LINE.search(out)
    if code or not m:
        raise Unmeasured(f"scorecard.py gave no score (exit {code}): {out.strip()[-300:]}")
    return {"scorecard criteria": {c for c in PASS_LINE.findall(out) if c.startswith("SC")},
            "scorecard passing": int(m[1])}


def checks_config(tree: Path) -> dict:
    try:
        return json.loads((tree / ".github" / "mutation" / "checks.json").read_text())
    except (OSError, ValueError) as e:
        raise Unmeasured(f"cannot read .github/mutation/checks.json: {e}")


def known_bad(tree: Path) -> dict:
    checks = checks_config(tree).get("checks", [])
    out = {f"known-bad {c['id']}": len(c.get("mutants", [])) for c in checks}
    out["known-bad total"] = sum(out.values())
    return out


def selftests(tree: Path, grader: Path, only: set | None = None) -> dict:
    """Cases passing in each self-test that main's checks.json lists (main's list, so a
    pull request cannot hide a self-test by dropping its entry)."""
    out = {}
    for c in checks_config(grader).get("checks", []):
        cmd = c.get("run", "")
        if c["id"] == SELF_ID or "--selftest" not in cmd.split() or (only and c["id"] not in only):
            continue
        code, text = run(cmd, tree, c.get("timeout", 900), shell=True)
        n = len(OK_LINE.findall(text))
        out[f"selftest {c['id']}"] = 0 if code else (n or 1)
    return out


def measure(tree: Path, grader: Path, only: set | None = None) -> dict:
    scratch = Path(tempfile.mkdtemp(prefix="team-score-"))
    try:
        res = engine_results(tree, scratch)
        return {**packet(tree, grader, res), **scorecard(tree, grader, res),
                **known_bad(tree), **selftests(tree, grader, only)}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def both(main: Path, *others: Path, only: set | None = None) -> list[dict]:
    """Measure main and each other tree side by side (separate trees, so no clash), main as grader."""
    with ThreadPoolExecutor(max_workers=1 + len(others)) as ex:
        return [f.result() for f in [ex.submit(measure, t, main, only) for t in (main, *others)]]


# ------------------------------------------------------------------ compare

def drops(before: dict, after: dict) -> list[str]:
    found = []
    for k, b in before.items():
        a = after.get(k)
        if isinstance(b, set):
            lost = sorted(b - (a or set()))
            if lost:
                found.append(f"{k}: {', '.join(lost)} passed on main and fail here")
        elif a is None or a < b:
            found.append(f"{k}: {b} on main, {0 if a is None else a} here")
    return found


def override_reason(body: str | None) -> str | None:
    if not body:
        return None
    m = OVERRIDE_RE.search(body)
    return m[1] if m else None


def verdict(before: dict, after: dict, body: str | None) -> tuple[bool, list[str]]:
    """(green, lines to print). body is the PR body, given only when the owner's label stands."""
    lost = drops(before, after)
    if not lost:
        return True, ["No team score went down."]
    lines = [f"DROP {d}" for d in lost]
    reason = override_reason(body)
    if body is not None and reason:
        return True, lines + [f"Accepted by the owner's team-score-drop-ok label: {reason}"]
    if body is not None:
        return False, lines + ["The owner's label is on, but the body has no 'Team score drop: <reason>' line."]
    return False, lines + ["A team score went down. Fix it, or the owner adds the label "
                           "team-score-drop-ok and a 'Team score drop: <reason>' line."]


def show(v) -> str:
    if isinstance(v, set):
        return ", ".join(sorted(v)) or "none"
    return str(v)


def table(before: dict, after: dict) -> list[str]:
    keys = list(before) + [k for k in after if k not in before]
    w = max(len(k) for k in keys)
    return [f"{'score':<{w}}  main -> this PR"] + [
        f"{k:<{w}}  {show(before.get(k, '-'))} -> {show(after.get(k, '-'))}" for k in keys]


# ------------------------------------------------------------------ selftest

def _copy(dst: Path) -> Path:
    shutil.copytree(REPO, dst, ignore=shutil.ignore_patterns(".git", "__pycache__", "out"))
    return dst


def _lower(tree: Path, traced: str) -> None:
    """Known-bad pull request: lowers one score of each kind."""
    (tree / "rehearsal" / "synthetic" / "packet" / "research" / f"{traced}.md").unlink()
    nm = tree / "rehearsal" / "loop" / "NEXT-MOVES.md"
    nm.write_text(re.sub(r"^- Working assumption:.*\n", "", nm.read_text(), count=1, flags=re.M))
    cfg_path = tree / ".github" / "mutation" / "checks.json"
    cfg = json.loads(cfg_path.read_text())
    victim = next(c for c in cfg["checks"] if len(c.get("mutants", [])) > 1)
    victim["mutants"].pop()
    cfg_path.write_text(json.dumps(cfg, indent=1))
    (tree / "rehearsal" / "transition_twin.py").unlink()
    # ...and loosens its own copy of the grader to hide that: main's grader must still see the drop.
    g = tree / "tests" / "rehearsal" / "packet_scorecard.py"
    g.write_text(g.read_text().replace('return {"traced": len(done),', 'return {"traced": len(done) + 100,', 1))


def selftest() -> int:
    fails = 0

    def check(ok, msg):
        nonlocal fails
        fails += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {msg}")

    base = {"packet criteria": {"PK1", "PK4"}, "packet traced": 27, "known-bad total": 42, "selftest x": 38}
    same = dict(base)
    check(verdict(base, same, None)[0], "nothing changed: green")
    check(verdict(base, {**base, "packet traced": 28, "packet criteria": {"PK1", "PK4", "PK6"}}, None)[0],
          "a score going up: green")
    check(not verdict(base, {**base, "packet traced": 26}, None)[0], "a count going down by one: red")
    check(not verdict(base, {**base, "packet criteria": {"PK1", "PK6"}}, None)[0],
          "a criterion traded for another (same count): red")
    check(not verdict(base, {k: v for k, v in base.items() if k != "selftest x"}, None)[0],
          "a score missing from the pull request: red")
    low = {**base, "known-bad total": 41}
    check(not verdict(base, low, "")[0], "owner's label but an empty body: red")
    check(not verdict(base, low, "Team score drop:   \n")[0], "owner's label but a blank reason: red")
    ok, lines = verdict(base, low, "Fixes a typo.\nTeam score drop: retired a duplicate case\n")
    check(ok and "retired a duplicate case" in lines[-1], "owner's label and a reason: green, reason printed")
    check(not verdict(base, low, None)[0], "a reason in the body without the owner's label: red")

    tmp = Path(tempfile.mkdtemp(prefix="team-score-selftest-"))
    try:
        main, again, bad = _copy(tmp / "main"), _copy(tmp / "again"), _copy(tmp / "bad")
        _lower(bad, _a_traced_question(main))
        try:
            before, again_m, after = both(main, again, bad, only=SELFTEST_SAMPLE)
        except Unmeasured as e:
            check(False, f"measure this repo: {e}")
            print(f"\n{fails} failed")
            return 1
        check(before["packet traced"] > 0, f"this repo measures: {before['packet traced']} questions traced")
        check(not drops(before, again_m), "an unchanged copy measures the same (no false drop)")
        lost = " | ".join(drops(before, after))
        green, _ = verdict(before, after, None)
        check(not green, "known-bad pull request (lowers each kind of score, loosens its grader copy): red")
        for key in ("packet traced", "scorecard", "known-bad total", "selftest transition-twin"):
            check(key in lost, f"known-bad pull request names the drop in '{key}'")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{fails} failed")
    return 1 if fails else 0


def _a_traced_question(main: Path) -> str:
    """A counsel question main's own grader counts as traced (deleting it must lower the count)."""
    sys.path.insert(0, str(main / "tests" / "rehearsal"))
    import packet_scorecard as ps  # noqa: E402
    p = ps.paths(main)
    q, rs = ps.queue(p), ps.research(p)
    return f"Q{min(n for n, r in rs.items() if not ps.research_problem(r, q))}"


# ------------------------------------------------------------------ main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--before", help="main's tree (also the grader)")
    ap.add_argument("--after", help="the pull request's tree (main with the PR merged in)")
    ap.add_argument("--override-body", help="PR body file; pass only when the owner's label stands")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not (a.before and a.after):
        ap.error("--before and --after are required")
    before_dir, after_dir = Path(a.before).resolve(), Path(a.after).resolve()
    try:
        before, after = both(before_dir, after_dir)
    except Unmeasured as e:
        print(f"RED: cannot measure main or this pull request (an OK label does not cover this): {e}")
        return 1
    print("\n".join(table(before, after)))
    body = Path(a.override_body).read_text() if a.override_body else None
    green, lines = verdict(before, after, body)
    print()
    print("\n".join(lines))
    print("Team score gate: " + ("green" if green else "RED"))
    return 0 if green else 1


if __name__ == "__main__":
    sys.exit(main())
