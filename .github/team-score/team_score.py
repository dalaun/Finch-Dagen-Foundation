#!/usr/bin/env python3
"""Team-score gate: a pull request may not lower a team score, even when its own checks pass.

A pull request is graded on the team's result, not only on its own checks. This
script measures every team score twice, on main (before) and on main with the
pull request merged in (after), and goes red if any score went down.

Team scores (each is computed by a grader that already exists; none is new):
  packet     tests/rehearsal/packet_scorecard.py: which of PK1..PK7 pass, how many pass,
             how many counsel questions are traced, how many top-tier questions are traced
  scorecard  rehearsal/synthetic/scorecard.py: which of SC1..SC7 pass, how many pass
  known-bad  .github/mutation/checks.json: which known-bad cases each check has, each one
             fingerprinted by its content (a case swapped for a weaker one is a drop)
  selftest   every self-test listed in checks.json: which of its cases pass, by the case's
             own line (digits ignored), not how many

Beside the scores, the gate is red when this pull request adds a counsel question number
that another open pull request also adds for a different question (siblings checked
together, not one at a time).

Rule it follows (verifier loop, RULE-missing-means-red): every input must be present,
fresh to this push, the real thing and not a stand-in, and from a job that ran.

The graders always come from main, so a pull request cannot loosen a grader to keep
its score. The engine (synthetic_year.py, rehearsal_run.py) and the self-tests come
from each side, because they are what is being scored. Quotes are not re-read here
(PK3 needs the network); keystone already re-reads every quote on every pull request.

An intended drop can pass only with the owner's OK: the workflow passes --override-body
only when the owner applied the label team-score-drop-ok after the latest push (the push
time is GitHub's own: when the first workflow run for that commit was created), and the
pull request body must then hold a line "Team score drop: <reason>". Anything the gate
cannot measure is red, with or without an OK.

  python3 .github/team-score/team_score.py --before MAIN_DIR --after PR_DIR [--override-body FILE]
  python3 .github/team-score/team_score.py --siblings --before MAIN_DIR --after PR_DIR --pr N --repo OWNER/NAME
  python3 .github/team-score/team_score.py --label-ok --labeler WHO --labeled-at T --owner WHO --pushed-at T [--moved-at T]
  python3 .github/team-score/team_score.py --selftest
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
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
SWAPPED = "owl-lint"  # the self-test weakens one of this check's cases in place
OK_LINE = re.compile(r"^\s*ok\b", re.M)
PASS_LINE = re.compile(r"^PASS ((?:PK|SC)\d+)\b", re.M)
PACKET_LINE = re.compile(r"^Packet: (\d+) of \d+ pass; traced (\d+) of \d+ \(top tier (\d+) of \d+", re.M)
SCORECARD_LINE = re.compile(r"^Scorecard: (\d+) of \d+ pass", re.M)
QUESTION_LINE = re.compile(r"^## Q(\d+)\.\s*(.*?)\s*$", re.M)
WORKFLOW = REPO / ".github" / "workflows" / "team-score.yml"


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


def fingerprint(m: dict) -> str:
    """A known-bad case by its content (everything but the plain-words 'why')."""
    body = json.dumps({k: v for k, v in m.items() if k != "why"}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:10]


def known_bad(tree: Path) -> dict:
    """Each check's known-bad cases by content, so a case swapped for a weaker one with the same
    id is a drop, not a tie. Pending cases are known gaps, not coverage."""
    checks = checks_config(tree).get("checks", [])
    out = {f"known-bad {c['id']}": {f"{m.get('id')}#{fingerprint(m)}" for m in c.get("mutants", [])
                                     if not m.get("pending")} for c in checks}
    out["known-bad total"] = sum(len(v) for v in out.values())
    return out


NUMBER = re.compile(r"(?<![A-Za-z_])\d+(?:\.\d+)?(?![A-Za-z_\d])")


def mask(line: str) -> str:
    """A bare number (a count, a total, a day count) becomes '#'. A number in a citation stays,
    because it names the case: '674(b)(6)' and '674(b)(7)' are two cases, not one. A number counts
    as a citation part when a '(' follows it, or it sits alone inside '(...)'."""
    def sub(m):
        before, after = line[m.start() - 1:m.start()], line[m.end():m.end() + 1]
        return m[0] if after == "(" or (before == "(" and after == ")") else "#"
    return NUMBER.sub(sub, line)


def cases(code: int, text: str) -> set:
    """The passing cases of one self-test run, by their own lines. A bare number in a message
    (a count, a total) is ignored so it does not read as a new case; a name with a number in it
    (SK1, Q36, PK2) or a citation (674(b)(6)) is kept. Two lines that read the same are two cases, not one.
    A red run passes no case."""
    if code:
        return set()
    seen: dict[str, int] = {}
    found = set()
    for ln in text.splitlines():
        if OK_LINE.match(ln):
            key = mask(" ".join(ln.split()[1:]))
            seen[key] = seen.get(key, 0) + 1
            found.add(key if seen[key] == 1 else f"{key} (copy {seen[key]})")
    return found or {"(green, prints no cases)"}


def selftests(tree: Path, grader: Path, only: set | None = None) -> dict:
    """Cases passing in each self-test that main's checks.json lists (main's list, so a
    pull request cannot hide a self-test by dropping its entry). On main itself a listed
    self-test that is red or missing is Unmeasured, not 'no cases': red on main scores none,
    and none on main can never drop, so the gate would be blind to it. The one exception is a
    self-test main marks pending because its files have not landed."""
    out = {}
    on_main = tree.resolve() == grader.resolve()
    for c in checks_config(grader).get("checks", []):
        cmd = c.get("run", "")
        if c["id"] == SELF_ID or "--selftest" not in cmd.split() or (only and c["id"] not in only):
            continue
        if on_main and c.get("pending") and any(not (tree / r).exists() for r in c.get("requires", [])):
            continue
        code, text = run(cmd, tree, c.get("timeout", 900), shell=True)
        if on_main and code:
            raise Unmeasured(f"main's self-test {c['id']} is red or missing (exit {code}), so a drop in it "
                             f"cannot be seen: {text.strip()[-200:]}")
        out[f"selftest {c['id']}"] = cases(code, text)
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
                more = f" and {len(lost) - 3} more" if len(lost) > 3 else ""
                found.append(f"{k}: {'; '.join(lost[:3])}{more} on main, missing here")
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
        if len(v) > 7 or any("#" in x or " " in x for x in v):
            return f"{len(v)} cases"
        return ", ".join(sorted(v)) or "none"
    return str(v)


# ------------------------------------------------------------------ siblings and the owner's OK

def questions(text: str) -> dict:
    """Counsel question number -> its heading, from counsel-queue.md."""
    return {int(n): t for n, t in QUESTION_LINE.findall(text or "")}


def clashes(main_q: dict, mine: dict, others: dict) -> list[str]:
    """A question number this pull request adds that another open pull request also adds for a
    different question. others: PR number -> its questions."""
    out = []
    for n, title in sorted(mine.items()):
        if n in main_q:
            continue
        for pr, theirs in sorted(others.items()):
            if n in theirs and n not in main_q and theirs[n] != title:
                out.append(f"Q{n}: this pull request adds '{title}', open pull request #{pr} adds '{theirs[n]}'")
    return out


def _api(path: str, raw: bool = False):
    import urllib.error
    import urllib.request
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise Unmeasured("no GitHub token, so the other open pull requests cannot be read")
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28",
        "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read().decode()
    except urllib.error.HTTPError as e:
        if raw and e.code == 404:
            return None  # the file is not in that pull request: a real answer, not a gap
        raise Unmeasured(f"GitHub API {path}: HTTP {e.code}")
    except OSError as e:
        raise Unmeasured(f"GitHub API {path}: {e}")
    return body if raw else json.loads(body)


def siblings(main: Path, tree: Path, repo: str, pr: int) -> list[str]:
    rel = "rehearsal/synthetic/counsel-queue.md"
    read = lambda t: (t / rel).read_text() if (t / rel).exists() else ""  # noqa: E731
    others, page = {}, 1
    while True:
        pulls = _api(f"/repos/{repo}/pulls?state=open&base=main&per_page=100&page={page}")
        for p in pulls:
            if p["number"] != pr:
                others[p["number"]] = questions(_api(f"/repos/{repo}/contents/{rel}?ref={p['head']['sha']}", raw=True))
        if len(pulls) < 100:
            break
        page += 1
    return clashes(questions(read(main)), questions(read(tree)), others)


def label_ok(labeler: str, labeled_at: str, owner: str, pushed_at: str, moved_at: str = "") -> tuple[bool, str]:
    """The owner's drop-OK label counts only when the owner put it on after the latest push.
    pushed_at: when the first workflow run for the head commit was created (a new commit).
    moved_at: the latest force-push or branch restore (an older commit made head again, which
    reuses that commit's old run time). The latest of the two is the latest push.
    Times are GitHub's own ISO times (2026-12-01T09:00:00Z), compared as times."""
    if pushed_at and moved_at and moved_at > pushed_at:
        pushed_at = moved_at
    if not labeler or not labeled_at:
        return False, "no labeled event found for the label"
    if labeler != owner:
        return False, f"the label was put on by '{labeler}', not the owner"
    if not pushed_at:
        return False, "cannot tell when the latest commit was pushed, so the label may be older than it"
    if labeled_at <= pushed_at:
        return False, f"the label ({labeled_at}) is older than the latest push ({pushed_at}): it covers an earlier commit"
    return True, f"the owner put the label on at {labeled_at}, after the latest push at {pushed_at}"


GATE_CMD = 'python3 "$RUNNER_TEMP/main/.github/team-score/team_score.py"'
OWNER_OK_EXPR = "${{ needs.owner-ok.result == 'success' && needs.owner-ok.outputs.ok == 'true' }}"
OK_FROM_GATE = "ok=$(printf '%s\\n' \"$out\" | sed -n 's/^ok=//p')"


def _guard():
    sys.path.insert(0, str(REPO / ".github" / "mutation"))
    import mutation_guard  # noqa: E402  the guard's reader: text in a workflow is not a run
    return mutation_guard


def workflow_problems(path: Path) -> list[str]:
    """The gate's own workflow must fail closed, read by its structure, not its text: the gate
    runs even when the label check fails, the verdict step really runs main's gate, and the
    owner's OK counts only when the label check succeeded for this pull request's latest push."""
    try:
        import yaml
        wf = yaml.safe_load(path.read_text())
        mg = _guard()
    except Exception as e:  # missing PyYAML, the guard or a broken file: cannot prove it, so red
        return [f"cannot read {path.name}: {e}"]
    jobs = wf.get("jobs") or {}
    gate, owner = jobs.get("gate") or {}, jobs.get("owner-ok") or {}
    probs = []
    if str(gate.get("if", "")).strip() != "${{ !cancelled() }}":
        probs.append("gate job lacks 'if: ${{ !cancelled() }}': a failed label check would skip the gate, "
                     "and a skipped required check counts as passing")
    for name, job in (("gate", gate), ("owner-ok", owner)):
        if job.get("continue-on-error") not in (None, False):
            probs.append(f"{name} job has continue-on-error, so its red would not count")
    verdicts = [st for st in gate.get("steps") or [] if "OWNER_OK" in (st.get("env") or {})]
    if len(verdicts) != 1:
        probs.append("the gate job needs exactly one verdict step (the one with OWNER_OK)")
    for st in verdicts:
        if " ".join(str(st["env"]["OWNER_OK"]).split()) != OWNER_OK_EXPR:
            probs.append("OWNER_OK is not exactly 'the label check succeeded and said ok', so an OK could "
                         "come from a failed or skipped label check")
        if st.get("if") is not None or st.get("continue-on-error") not in (None, False):
            probs.append("the verdict step has an 'if' or continue-on-error, so its red may not count")
        ran, why = mg.runs_cmd(str(st.get("run") or ""), GATE_CMD, st.get("shell"))
        if not ran:
            probs.append(f"the verdict step does not really run main's gate: {why}")
    if owner.get("if") is not None:
        probs.append("owner-ok job has an 'if', so the label check may not run")
    oks = [st for st in owner.get("steps") or [] if isinstance(st, dict) and st.get("id") == "ok"]
    if len(oks) != 1:
        probs.append("owner-ok needs exactly one step with id 'ok'")
        return probs
    st = oks[0]
    body = str(st.get("run") or "")
    lines = mg.logical_lines(body)
    if st.get("if") is not None or st.get("continue-on-error") not in (None, False):
        probs.append("the label check step has an 'if' or continue-on-error")
    if not lines or lines[0] != "set -euo pipefail":
        probs.append("the label check step does not start with 'set -euo pipefail'")
    bare = re.sub(r"'[^']*'", "''", re.sub(r'"(?:[^"\\]|\\.)*"', '""', "\n".join(lines)))
    if "||" in bare:  # outside quotes and comments: an awk program's || is not the shell's
        probs.append("the label check step has an '||', which can swallow a failure")
    for ln in lines:
        for seg in re.split(r"\s*(?:&&|;)\s*", ln):
            if re.match(r"^ok=", seg) and seg not in ("ok=false", OK_FROM_GATE):
                probs.append(f"the label check sets ok another way ('{seg[:60]}'): only main's gate may say ok")
    text = norm_ws(body)
    if "--label-ok" not in text or "$HEAD_SHA" not in text:
        probs.append("owner-ok does not check the label against the latest push time")
    if "head_ref_force_pushed" not in text or "--moved-at" not in text:
        probs.append("owner-ok does not count a force-push back to an older commit as a push")
    runs = next((ln for ln in lines if "actions/runs?head_sha=$HEAD_SHA" in ln), "")
    if not ("--paginate" in runs and "event=pull_request" in runs and ".number == $PR" in runs):
        probs.append("owner-ok's push time is not this pull request's own first run for the commit (all pages, "
                     "pull_request runs naming this PR): a commit pushed to another branch first would date it early")
    return probs


def norm_ws(s: str) -> str:
    return " ".join(s.split())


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
    swapped = next(c for c in cfg["checks"] if c["id"] == SWAPPED)
    m = next(m for m in swapped["mutants"] if "write" in m or "replace" in m)
    m["write" if "write" in m else "replace"] += " "  # the same case, quietly weaker: same id, same count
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

    kb = {"known-bad c": {"loose#aaaa", "planted#bbbb"}}
    check(not verdict(kb, {"known-bad c": {"loose#aaaa", "planted#cccc"}}, None)[0],
          "a known-bad case swapped for another with the same id and count: red (content, not count)")
    check(fingerprint({"id": "x", "find": "a < b", "replace": "a <= b"}) !=
          fingerprint({"id": "x", "find": "a < b", "replace": "a < b + 0"}), "two cases with one id fingerprint apart")
    check(fingerprint({"id": "x", "why": "one", "write": "1"}) == fingerprint({"id": "x", "why": "two", "write": "1"}),
          "rewording a case's 'why' is not a change")
    st = {"selftest s": cases(0, "ok    limit holds\nok    a 12-day window\nFAIL  other\n")}
    check(not verdict(st, {"selftest s": cases(0, "ok    limit holds\nok    something else\n")}, None)[0],
          "a self-test case swapped for another (same count): red")
    check(not drops(st, {"selftest s": cases(0, "ok    limit holds\nok    a 30-day window\n")}),
          "a number changing inside a case's line is not a new case")
    check(cases(1, "ok    x\n") == set(), "a red self-test passes no case")
    sk = {"selftest s": cases(0, "ok    SK1 renamed: same verdicts\nok    SK3 renamed: same verdicts\n")}
    check(not verdict(sk, {"selftest s": cases(0, "ok    SK3 renamed: same verdicts\n")}, None)[0],
          "two cases that differ only in their name's number (SK1, SK3): dropping one is red")
    check(not verdict({"selftest s": cases(0, "ok    SK1 holds\n")}, {"selftest s": cases(0, "ok    SK3 holds\n")}, None)[0],
          "case SK1 swapped for case SK3 (same count): red")
    twin = {"selftest s": cases(0, "ok    same line\nok    same line\n")}
    check(not verdict(twin, {"selftest s": cases(0, "ok    same line\n")}, None)[0],
          "two cases with the very same line: dropping one is red")

    main_q = {1: "Old", 2: "Old two"}
    check(bool(clashes(main_q, {**main_q, 38: "Rent"}, {114: {38: "Hiring"}})),
          "two open pull requests add Q38 for different questions: red")
    check(not clashes(main_q, {**main_q, 38: "Rent"}, {114: {38: "Rent"}}), "the same new question in both: no clash")
    check(not clashes(main_q, {**main_q, 38: "Rent"}, {114: {39: "Hiring"}}), "different new numbers: no clash")
    check(not clashes(main_q, main_q, {114: {2: "Old two changed"}}), "an existing question edited elsewhere: no clash")

    t0 = "2026-12-01T09:00:00Z"
    check(label_ok("dalaun", "2026-12-01T09:05:00Z", "dalaun", t0)[0], "owner's label after the latest push: counts")
    check(not label_ok("dalaun", "2026-12-01T08:55:00Z", "dalaun", t0)[0],
          "owner's label from before the latest push (a cancelled run left it on): does not count")
    check(not label_ok("bot", "2026-12-01T09:05:00Z", "dalaun", t0)[0], "a label someone else put on: does not count")
    check(not label_ok("dalaun", "2026-12-01T09:05:00Z", "dalaun", "")[0], "push time unknown: does not count")
    check(not label_ok("dalaun", "2026-12-01T09:05:00Z", "dalaun", t0, "2026-12-01T09:10:00Z")[0],
          "a force-push back to an older commit after the label: does not count")
    check(label_ok("dalaun", "2026-12-01T09:05:00Z", "dalaun", t0, "2026-12-01T08:00:00Z")[0],
          "a force-push before the label and the push: the label still counts")
    probs = workflow_problems(WORKFLOW)
    check(not probs, "the gate's own workflow fails closed" + (f": {probs}" if probs else ""))
    # Text is not a run (Grokbot H1): each of these keeps the words the old substring test looked for.
    wtext = WORKFLOW.read_text()
    gate_call = 'python3 "$RUNNER_TEMP/main/.github/team-score/team_score.py" "${args[@]}"'
    ok_call = "out=$(python3 .github/team-score/team_score.py --label-ok"
    runs_q = '"repos/$REPO/actions/runs?head_sha=$HEAD_SHA&event=pull_request&per_page=100"'
    bad_wfs = {
        "'|| true' after main's gate in the verdict step": wtext.replace(gate_call, gate_call + " || true"),
        "main's gate only inside an echo": wtext.replace(gate_call, "echo '" + gate_call + "'"),
        "an 'exit 0' before main's gate": wtext.replace("          # Main's copy of the gate", "          exit 0\n          # Main's copy of the gate"),
        "'|| true' inside OWNER_OK": wtext.replace("needs.owner-ok.outputs.ok == 'true' }}", "needs.owner-ok.outputs.ok == 'true' || true }}"),
        "continue-on-error on the verdict step": wtext.replace("      - name: No team score goes down\n",
                                                               "      - name: No team score goes down\n        continue-on-error: true\n"),
        "'ok=true' set by hand in the label check": wtext.replace('          echo "ok=$ok" >> "$GITHUB_OUTPUT"',
                                                                  '          ok=true\n          echo "ok=$ok" >> "$GITHUB_OUTPUT"'),
        "'|| true' after the label check's gate call": wtext.replace(ok_call, "out=$(python3 .github/team-score/team_score.py --label-ok || true"),
        "push time from any branch's runs, first page only (H3)": wtext.replace(
            "--paginate " + runs_q, runs_q.replace("&event=pull_request", "")),
    }
    wtmp = Path(tempfile.mkdtemp(prefix="team-score-wf-"))
    try:
        for label, text in bad_wfs.items():
            if text == wtext:
                check(False, f"workflow case '{label}' changed nothing (stale case)")
                continue
            (wtmp / "team-score.yml").write_text(text)
            check(bool(workflow_problems(wtmp / "team-score.yml")), f"the gate's workflow with {label}: red")
    finally:
        shutil.rmtree(wtmp, ignore_errors=True)
    # Citations name cases (Grokbot H5): 674(b)(6) and 674(b)(7) are two cases; a count in parentheses is not.
    cite = {"selftest s": cases(0, "ok    withhold income: non-grantor (674(b)(6))\n")}
    check(not verdict(cite, {"selftest s": cases(0, "ok    withhold income: non-grantor (674(b)(7))\n")}, None)[0],
          "a case citing 674(b)(6) swapped for one citing 674(b)(7): red")
    check(not drops({"selftest s": cases(0, "ok    PK1 fails (2 of 3 traced)\n")},
                    {"selftest s": cases(0, "ok    PK1 fails (3 of 4 traced)\n")}),
          "a count inside parentheses changing is not a new case")
    # Missing on main is red too (Grokbot H4): a self-test listed on main and red there is unmeasured.
    ft = Path(tempfile.mkdtemp(prefix="team-score-main-"))
    try:
        (ft / ".github" / "mutation").mkdir(parents=True)
        (ft / "st.py").write_text("import sys\nprint('ok    one case')\nsys.exit(1)\n")
        (ft / ".github" / "mutation" / "checks.json").write_text(json.dumps({"checks": [
            {"id": "st", "run": "python3 st.py --selftest"},
            {"id": "later", "run": "python3 later.py --selftest", "requires": ["later.py"], "pending": "x"}]}))
        try:
            selftests(ft, ft)
            check(False, "a self-test red on main is unmeasured, not 'no cases'")
        except Unmeasured:
            check(True, "a self-test red on main is unmeasured, not 'no cases'")
        (ft / "st.py").write_text("print('ok    one case')\n")
        check(selftests(ft, ft) == {"selftest st": {"one case"}},
              "a self-test main marks pending (its files not landed) is skipped, not red")
    finally:
        shutil.rmtree(ft, ignore_errors=True)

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
        check("known-bad " + SWAPPED in lost, "a known-bad case weakened in place (same id, same count) is named")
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
    ap.add_argument("--siblings", action="store_true", help="check the other open pull requests' question numbers")
    ap.add_argument("--pr", type=int)
    ap.add_argument("--repo")
    ap.add_argument("--label-ok", action="store_true", help="does the owner's label count for the latest push?")
    ap.add_argument("--labeler", default="")
    ap.add_argument("--labeled-at", default="")
    ap.add_argument("--owner", default="")
    ap.add_argument("--pushed-at", default="")
    ap.add_argument("--moved-at", default="", help="latest force-push or branch restore, if any")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.label_ok:
        ok, why = label_ok(a.labeler, a.labeled_at, a.owner, a.pushed_at, a.moved_at)
        print(why)
        print(f"ok={'true' if ok else 'false'}")
        return 0
    if a.siblings:
        if not (a.before and a.after and a.pr and a.repo):
            ap.error("--siblings needs --before, --after, --pr and --repo")
        try:
            found = siblings(Path(a.before).resolve(), Path(a.after).resolve(), a.repo, a.pr)
        except Unmeasured as e:
            print(f"RED: cannot read the other open pull requests: {e}")
            return 1
        print("\n".join(f"CLASH {c}" for c in found) or "No question number clashes with another open pull request.")
        print("Sibling check: " + ("RED (renumber one of them)" if found else "green"))
        return 1 if found else 0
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
