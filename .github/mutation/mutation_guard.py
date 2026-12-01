#!/usr/bin/env python3
"""Mutation guard: every check must prove it can fail.

A check that is green on a broken input catches nothing. This guard keeps a
list of known-bad cases ("mutants"), one or more per check, in checks.json.
Each mutant loosens a rule in the check's own code or plants a broken input,
then runs the check. The guard is red when:

  SURVIVED     the check stayed green on its known-bad case
  CRASHED      the check went red only because the mutant broke Python or
               the shell (a traceback is not a catch)
  STALE        the text a mutant edits is gone, so the case no longer tests
               anything (update the mutant when the check changes)
  BASELINE     the check is red on the clean tree, so no mutant can be judged
  NOT WIRED    no pull-request workflow step really runs the check: its command
               must sit in a step's run script (not a comment), with no "if:"
               on the step or job and no continue-on-error, in a workflow whose
               path filter (if any) covers every file in the check's "source".
               A check run through another ("wired_via") counts only when that
               check's clean run prints an ok line naming it ("wired_proof").
  PENDING      (not red) a check whose "requires" files have not landed, with a
               "pending" note saying who lands it. Without the note it is
               CONFIG: a missing file is never silently green.
  UNLISTED     a file that looks like a check (see "discover") is in no
               entry and not exempt, so it has no known-bad case
  KILLED       a mutant marked "pending" (a known gap, with the fix named) is
               now caught: drop "pending" so the gap stays closed
  WEAKENED     a known-bad case on main was changed or dropped here, and main's
               version of it now survives on this tree: the check got weaker. A
               case whose text is gone here is "retired", not red (the code moved)
  DROPPED      a check on main is gone from checks.json while its files remain
  BASE         main's checks.json cannot be read, so a case weakened in place
               cannot be ruled out

Analogy: a smoke detector test button. Pressing it proves the alarm can
sound. This guard presses every button on every pull request.

  python3 .github/mutation/mutation_guard.py                 everything
  python3 .github/mutation/mutation_guard.py --static        wiring and listing only (seconds)
  python3 .github/mutation/mutation_guard.py --only ID[,ID]  some checks
  python3 .github/mutation/mutation_guard.py --list          inventory table
  python3 .github/mutation/mutation_guard.py --selftest      the guard's own known-bad cases
  --base REF   the main to compare known-bad cases with (default HEAD^1: on a pull request
               the merge commit's first parent, which is main)

Each check runs in its own throwaway git worktree of HEAD, so the real
checkout is never edited. Standard library plus PyYAML (reading a workflow's
structure is what proves a step runs; without PyYAML every check is NOT WIRED,
never green). Same file in every repo; only checks.json differs.

Rule it follows: missing means red (RULE-missing-means-red in the verifier loop):
evidence must be present, fresh, specific and from a job that ran.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import yaml  # the workflow's structure, not its text, proves a step runs
except ImportError:  # fail closed: see wired()
    yaml = None

HERE = Path(__file__).resolve().parent
CRASH = re.compile(r"Traceback \(most recent call last\)|SyntaxError:|IndentationError:|"
                   r"NameError:|ModuleNotFoundError:|command not found|ReferenceError:|"
                   r"SyntaxError \[|ERR_MODULE_NOT_FOUND")


def sh(cmd, cwd, timeout=None, env=None):
    t = time.time()
    try:
        p = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True, text=True,
                           timeout=timeout, env=env)
        return p.returncode, (p.stdout or "") + (p.stderr or ""), time.time() - t
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"") if isinstance(e.stdout, bytes) else (e.stdout or "")
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        return 124, out + f"\n[timed out after {timeout}s]", time.time() - t


def norm(s: str) -> str:
    return " ".join(s.split())


def fingerprint(m: dict) -> str:
    """A known-bad case by its content (everything but the plain-words 'why'); same as the team-score gate."""
    import hashlib
    body = json.dumps({k: v for k, v in m.items() if k != "why"}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:10]


def load_base(root: Path, config: Path, ref: str) -> dict:
    """{"cfg": main's checks.json} or {"error": why}. Missing means red: no base, no green."""
    try:
        rel = config.resolve().relative_to(root.resolve())
    except ValueError:
        return {"error": f"{config} is not inside {root}"}
    r = subprocess.run(["git", "show", f"{ref}:{rel.as_posix()}"], cwd=root, capture_output=True, text=True)
    if r.returncode:
        return {"error": f"git show {ref}:{rel.as_posix()} failed: {r.stderr.strip()[:200]}"}
    try:
        return {"cfg": json.loads(r.stdout)}
    except ValueError as e:
        return {"error": f"main's checks.json at {ref} is not valid JSON: {e}"}


def main_cases(cfg: dict, base: dict) -> tuple[dict, list]:
    """check id -> main's live known-bad cases this tree no longer has (by content), and rows for checks
    main has that are gone here."""
    here = {c["id"]: c for c in cfg["checks"]}
    old, rows = {}, []
    for bc in base["cfg"].get("checks", []):
        c = here.get(bc["id"])
        if c is None:
            rows.append(("dropped?", bc["id"], json.dumps(bc.get("source", []))))
            continue
        live = {fingerprint(m) for m in c.get("mutants", []) if not m.get("pending")}
        gone = [m for m in bc.get("mutants", []) if not m.get("pending") and fingerprint(m) not in live]
        if gone:
            old[bc["id"]] = gone
    return old, rows


# ------------------------------------------------------------------ static checks

PR_EVENTS = ("pull_request", "pull_request_target")
ALWAYS_IF = {"!cancelled()", "${{ !cancelled() }}", "always()", "${{ always() }}"}


def pr_filters(on):
    """The pull-request trigger's settings ({} when bare), or None when the workflow has none."""
    if isinstance(on, str):
        return {} if on in PR_EVENTS else None
    if isinstance(on, list):
        return {} if any(e in PR_EVENTS for e in on) else None
    if isinstance(on, dict):
        for e in PR_EVENTS:
            if e in on:
                return on[e] if isinstance(on[e], dict) else {}
    return None


def workflow_runs(root: Path, wf_dir: str) -> dict[str, dict]:
    """Workflow file -> its parsed form, for workflows that run on pull requests.
    {"_error": why} when the structure cannot be read (then nothing counts as wired)."""
    if yaml is None:
        return {"_error": {"why": "PyYAML is not installed, so no step can be proven to run"}}
    out = {}
    d = root.joinpath(wf_dir)
    for f in sorted(list(d.glob("*.yml")) + list(d.glob("*.yaml"))) if d.is_dir() else []:
        try:
            wf = yaml.safe_load(f.read_text()) or {}
        except yaml.YAMLError as e:
            out[str(f.relative_to(root))] = {"_bad": str(e)[:200]}
            continue
        on = wf.get("on", wf.get(True))
        filt = pr_filters(on)
        if filt is not None:
            wf["_pr"] = filt
            out[str(f.relative_to(root))] = wf
    return out


def script_lines(run: str) -> list[str]:
    """A step's run script without its comment lines (the one place comments are dropped)."""
    return [ln for ln in run.splitlines() if not ln.strip().startswith("#")]


def script(run: str) -> str:
    """A step's run script without its comment lines, on one line."""
    return norm(" ".join(script_lines(run)))


def gh_glob(pat: str) -> re.Pattern:
    """A GitHub path-filter pattern as a regex: '**' crosses folders, '*' and '?' do not."""
    out, i = "", 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pat.startswith("**", i):
            out, i = out + ".*", i + 2
        elif c == "*":
            out, i = out + "[^/]*", i + 1
        elif c == "?":
            out, i = out + "[^/]", i + 1
        elif c == "[":
            j = pat.find("]", i)
            if j < 0:
                raise ValueError(f"unsupported pattern {pat!r}")
            out, i = out + pat[i:j + 1], j + 1
        elif c in "+":
            raise ValueError(f"unsupported pattern {pat!r}")
        else:
            out, i = out + re.escape(c), i + 1
    return re.compile(out + r"\Z")


def filter_takes(filt: dict, src: str) -> bool:
    """Does a pull request touching src run this workflow, by GitHub's rules? 'paths' is read in
    order, a later '!pattern' taking back an earlier match; 'paths-ignore' starts from every file."""
    if "paths" in filt:
        took = False
        for p in filt.get("paths") or []:
            neg = str(p).startswith("!")
            if gh_glob(str(p)[1:] if neg else str(p)).match(src):
                took = not neg
        return took
    if "paths-ignore" in filt:
        return not any(gh_glob(str(p)).match(src) for p in filt.get("paths-ignore") or [])
    return True


CONTROL_OPEN = re.compile(r"^(if|case|for|while|until|select)\b|^\{\s*$|^[A-Za-z_][A-Za-z0-9_]*\s*\(\)\s*\{")
CONTROL_CLOSE = re.compile(r"^(fi|esac|done|\})\b")
ASSIGN = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S*)\s+)+")


def logical_lines(run: str) -> list[str]:
    """A run script's lines, continuation lines joined and comment lines dropped."""
    out, cur = [], ""
    for ln in script_lines(run):
        s = ln.strip()
        if not cur and not s:
            continue
        if s.endswith("\\"):
            cur += s[:-1] + " "
            continue
        out.append(norm(cur + s))
        cur = ""
    if cur:
        out.append(norm(cur))
    return out


def runs_cmd(run: str, cmd: str, shell: str | None = None) -> tuple[bool, str]:
    """Does this run script really run cmd, so that a red cmd turns the step red?
    Text is not a run: cmd must start a command at the top level of the script (not inside
    an if, a loop, a function, quotes or a comment), nothing before it may end the script or
    switch off exit-on-error, and nothing after it on its line may swallow its exit code."""
    if shell is not None and str(shell).strip() not in ("bash", "sh"):
        return False, f"its step sets 'shell: {shell}', so a red command may not stop the step"
    depth, why = 0, "no step's run script holds it"
    for ln in logical_lines(run):
        if cmd in ln:
            segs = [s.strip() for s in re.split(r"\s*(?:&&|;)\s*", ln)]
            seg = next((s for s in segs if cmd in s), "")
            head = ASSIGN.sub("", seg)
            if not head.startswith(cmd):
                why = "it is text inside another command (an echo, a quote or a condition), not a command"
            elif depth:
                why = "it sits inside an if, a loop or a function, so it may not run"
            elif re.search(r"\|\|", ln[ln.index(cmd):]):
                why = "an '||' after it swallows its exit code"
            elif re.search(r"(?<![&|])&\s*$", seg) or re.search(r"(?<![&|])&(?![&>])", seg[len(cmd):]):
                why = "it runs in the background, so its exit code is not waited for"
            elif "|" in seg[len(cmd):] and str(shell or "bash").strip() == "sh":
                why = "it is piped under 'shell: sh' (no pipefail), so the pipe's last command decides"
            elif segs.index(seg) and any(re.match(r"^(if|while|until|!)\b", s) for s in segs[:segs.index(seg)]):
                why = "it sits inside a condition, so it may not run"
            else:
                return True, "runs"
            continue
        if re.match(r"^(exit|return)\b", ln) and not depth:
            return False, "an 'exit' before it ends the script first"
        if re.search(r"\bset\s+(\+e|\+o\s+errexit)\b", ln):
            return False, "'set +e' before it switches off exit-on-error"
        if re.match(r"^trap\b", ln):
            return False, "a 'trap' before it can change the script's exit code"
        if CONTROL_OPEN.match(ln) and not re.search(r"\b(fi|done|esac)\s*$|\}\s*$", ln):
            depth += 1
        elif CONTROL_CLOSE.match(ln):
            depth = max(0, depth - 1)
    return False, why


def trigger_problem(filt: dict) -> str | None:
    """The pull-request trigger must fire on new and updated pull requests into main."""
    types = filt.get("types")
    if types is not None:
        have = {str(x) for x in (types if isinstance(types, list) else [types])}
        lost = {"opened", "synchronize"} - have
        if lost:
            return f"its pull-request trigger has 'types' without {', '.join(sorted(lost))}, so it does not run on every push"
    try:
        if "branches" in filt:
            took = False
            for b in filt.get("branches") or []:
                bneg = str(b).startswith("!")
                if gh_glob(str(b)[1:] if bneg else str(b)).match("main"):
                    took = not bneg
            if not took:
                return "its pull-request trigger's 'branches' does not take main, so it never runs on these pull requests"
        if any(gh_glob(str(b)).match("main") for b in filt.get("branches-ignore") or []):
            return "its pull-request trigger's 'branches-ignore' leaves out main"
    except ValueError as e:
        return f"its pull-request trigger has a branch pattern the guard cannot read ({e})"
    return None


def job_gate(jobs: dict, jname: str, seen: tuple = (), own: bool = True) -> str | None:
    """Why this job may be skipped or its red not count, through every job it needs; None if it always runs.
    own=False skips the job's own 'if:' and continue-on-error (step_runs checks those itself)."""
    job = jobs.get(jname)
    if not isinstance(job, dict):
        return f"it needs job {jname}, which is not in the workflow"
    if jname in seen:
        return f"job {jname} needs itself"
    if own and job.get("if") is not None and str(job["if"]).strip() not in ALWAYS_IF:
        return f"job {jname} has 'if: {job['if']}', so it may not run"
    if own and job.get("continue-on-error") not in (None, False):
        return f"job {jname} has continue-on-error, so red would not count"
    needs = job.get("needs") or []
    for n in ([needs] if isinstance(needs, str) else needs):
        why = job_gate(jobs, str(n), seen + (jname,))
        if why:  # a needed job that is skipped skips this one too, and nothing goes red
            return f"job {jname} needs {n}: {why}"
    return None


def step_runs(wf: dict, cmd: str, sources: list[str] | None) -> tuple[bool, str]:
    """Does a step of this workflow really run cmd on every pull request that touches sources?"""
    why = "no step's run script holds it"
    filt = wf.get("_pr") or {}
    tp = trigger_problem(filt)
    if tp:
        return False, tp
    if "paths" in filt or "paths-ignore" in filt:
        try:
            covered = bool(sources) and all(filter_takes(filt, src) for src in sources)
        except ValueError as e:  # a pattern this guard cannot read: cannot prove it, so red
            return False, f"its path filter has a pattern the guard cannot read ({e})"
        if not covered:
            return False, "its workflow has a path filter that does not cover every source file of the check"
    jobs = wf.get("jobs") or {}
    for jname, job in jobs.items():
        for st in (job or {}).get("steps") or []:
            run = st.get("run") if isinstance(st, dict) else None
            if not isinstance(run, str) or cmd not in script(run):
                continue
            really, how = runs_cmd(run, cmd, st.get("shell") or (job.get("defaults") or {}).get("run", {}).get("shell")
                                   or (wf.get("defaults") or {}).get("run", {}).get("shell"))
            if not really:
                why = f"its step in job {jname}: {how}"
            elif job.get("if") is not None and str(job["if"]).strip() not in ALWAYS_IF:
                why = f"job {jname} has 'if: {job['if']}', so it may not run"
            elif job.get("continue-on-error") not in (None, False):
                why = f"job {jname} has continue-on-error, so red would not count"
            elif job_gate(jobs, jname, own=False):
                why = job_gate(jobs, jname, own=False)
            elif st.get("if") is not None and str(st["if"]).strip() not in ALWAYS_IF:
                why = f"its step in job {jname} has 'if: {st['if']}', so it may not run"
            elif st.get("continue-on-error") not in (None, False):
                why = f"its step in job {jname} has continue-on-error, so red would not count"
            else:
                return True, f"job {jname}"
    return False, why


def wired(check: dict, runs: dict, by_id: dict, more: tuple = ()) -> tuple[bool, str]:
    """more: the sources of the checks run through this one. A pull request touching any of them
    must also run this check's step, or the check run through it is skipped."""
    if "wired_via" in check:
        via = by_id.get(check["wired_via"])
        if not via:
            return False, f"wired_via names unknown check {check['wired_via']!r}"
        ok, where = wired(via, runs, by_id, more + tuple(check.get("source", [])))
        return ok, (f"through {via['id']} ({where})" if ok else f"through {via['id']}: {where}")
    if "_error" in runs:
        return False, runs["_error"]["why"]
    cmd = norm(check.get("wired", check["run"]))
    whys = []
    for f, wf in runs.items():
        if "_bad" in wf:
            whys.append(f"{f} is not valid YAML")
            continue
        ok, why = step_runs(wf, cmd, list(check.get("source", [])) + list(more))
        if ok:
            return True, f"{f} {why}"
        if why != "no step's run script holds it":
            whys.append(f"{f}: {why}")
    return False, "; ".join(whys) or f"'{cmd}' is in no step of a workflow that runs on pull requests"



def tracked(root: Path) -> list[str]:
    r = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, text=True)
    return [p for p in r.stdout.split("\0") if p]


def discovered(root: Path, rules: list[dict]) -> set[str]:
    files = tracked(root)
    hits = set()
    for rule in rules:
        pats = rule["glob"] if isinstance(rule["glob"], list) else [rule["glob"]]
        rx = re.compile(rule["grep"]) if rule.get("grep") else None
        for f in files:
            if not any(fnmatch.fnmatch(f, p) for p in pats):
                continue
            if any(fnmatch.fnmatch(f, p) for p in rule.get("not", [])):
                continue
            if rx:
                try:
                    if not rx.search(root.joinpath(f).read_text(errors="replace")):
                        continue
                except (OSError, UnicodeDecodeError):
                    continue
            hits.add(f)
    return hits


def static(root: Path, cfg: dict) -> list[tuple[str, str, str]]:
    """(status, check id or path, detail) for wiring and listing problems."""
    probs = []
    by_id = {c["id"]: c for c in cfg["checks"]}
    if len(by_id) != len(cfg["checks"]):
        probs.append(("CONFIG", "-", "two checks share an id"))
    runs = workflow_runs(root, cfg.get("workflows", ".github/workflows"))
    for c in cfg["checks"]:
        if c.get("pending") and not c.get("requires"):
            probs.append(("CONFIG", c["id"], "'pending' on a check is only for one whose 'requires' files have not landed"))
        if skipped(root, c):
            if not c.get("pending"):
                probs.append(("CONFIG", c["id"], "needs " + ", ".join(missing(root, c)) + ", which is not in this "
                              "tree, and no 'pending' note says who lands it (a missing file is red, never green)"))
            continue
        if c.get("pending"):
            probs.append(("CONFIG", c["id"], "its 'requires' files have landed: drop 'pending' so the check counts"))
        if c.get("wired_via") and not c.get("wired_proof"):
            probs.append(("CONFIG", c["id"], "wired_via needs a 'wired_proof': text of the ok line the parent check "
                          "prints only after it really ran this one"))
        ok, where = wired(c, runs, by_id)
        if not ok:
            probs.append(("NOT WIRED", c["id"], where))
        if not [m for m in c.get("mutants", []) if not m.get("pending")]:
            probs.append(("NO KNOWN-BAD", c["id"], "every check needs at least one mutant that is not pending"))
        for m in c.get("mutants", []):
            if not m.get("why"):
                probs.append(("CONFIG", f"{c['id']}/{m.get('id')}", "a mutant needs a plain-words 'why'"))
    covered = {s for c in cfg["checks"] for s in c.get("source", [])}
    exempt = {e["path"] for e in cfg.get("exempt", []) if e.get("why")}
    for f in sorted(discovered(root, cfg.get("discover", []))):
        if f not in covered and f not in exempt:
            probs.append(("UNLISTED", f, "looks like a check but has no entry in checks.json (add one with a known-bad case, or exempt it with a reason)"))
    if "_error" in runs or not any(step_runs(wf, "python3 .github/mutation/mutation_guard.py", None)[0]
                                   for wf in runs.values() if "_bad" not in wf):
        probs.append(("NOT WIRED", "mutation_guard", "no pull-request workflow step runs the guard itself"))
    return probs


def missing(root: Path, c: dict) -> list[str]:
    return [r for r in c.get("requires", []) if not root.joinpath(r).exists()]


def skipped(root: Path, c: dict) -> bool:
    return bool(missing(root, c))


def proof_problems(cfg: dict, todo: list[dict], outs: dict) -> list[tuple[str, str, str]]:
    """A check run through another counts only when the other's clean run printed its proof line."""
    probs = []
    for c in todo:
        via, proof = c.get("wired_via"), c.get("wired_proof")
        if not (via and proof):
            continue
        out = outs.get(via)
        if out is None:
            probs.append(("NOT WIRED", c["id"], f"{via} did not run clean here, so nothing proves it runs this check"))
        elif not re.search(r"^\s*ok\b.*" + re.escape(proof), out, re.M | re.I):
            probs.append(("NOT WIRED", c["id"], f"{via} ran, but printed no ok line naming '{proof}', so it "
                          "does not prove it runs this check"))
    return probs


# ------------------------------------------------------------------ mutants

class Stale(Exception):
    pass


def apply(wt: Path, m: dict) -> None:
    """One edit, or several under "edits" (for a move between files)."""
    for e in m.get("edits", [m]):
        edit(wt, e)
    if m.get("track") or m.get("commit"):
        subprocess.run(["git", "add", "-A"], cwd=wt, capture_output=True)
    if m.get("commit"):
        subprocess.run(["git", "-c", "user.name=mutation-guard", "-c", "user.email=guard@invalid",
                        "commit", "-qm", f"mutant {m['id']}", "--no-verify"], cwd=wt, capture_output=True)


def edit(wt: Path, m: dict) -> None:
    f = wt / m["file"]
    if "write" in m:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(m["write"])
    elif "append" in m:
        f.write_text(f.read_text() + m["append"])
    elif "delete" in m:
        if not f.exists():
            raise Stale(f"{m['file']} is gone")
        f.unlink()
    else:
        if not f.exists():
            raise Stale(f"{m['file']} is gone")
        text = f.read_text()
        n = text.count(m["find"])
        want = m.get("count", 1)
        if n != want:
            raise Stale(f"expected {want} copy of the text to edit in {m['file']}, found {n}")
        f.write_text(text.replace(m["find"], m["replace"]))


def reset(wt: Path, base: str) -> None:
    subprocess.run(["git", "reset", "-q", "--hard", base], cwd=wt, capture_output=True)
    subprocess.run(["git", "clean", "-qfd"], cwd=wt, capture_output=True)


def run_check(root: Path, cfg: dict, c: dict, verbose: bool, outs: dict | None = None,
              old: list | None = None) -> list[tuple[str, str, str]]:
    res = []
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True).stdout.strip()
    tmp = Path(tempfile.mkdtemp(prefix=f"mg-{c['id']}-"))
    wt = tmp / "wt"
    try:
        r = subprocess.run(["git", "worktree", "add", "-q", "--detach", str(wt), base], cwd=root,
                           capture_output=True, text=True)
        if r.returncode:
            return [("CONFIG", c["id"], "could not make a worktree: " + r.stderr.strip())]
        for link in cfg.get("link", []):
            if (root.joinpath(link)).exists() and not (wt / link).exists():
                os.symlink(root.joinpath(link), wt / link)
        for step in c.get("setup", []):
            code, out, _ = sh(step, wt, c.get("timeout", 900))
            if code:
                return [("BASELINE", c["id"], f"setup '{step}' failed: {out.strip()[-300:]}")]
        timeout = c.get("timeout", 900)
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        code, out, secs = sh(c["run"], wt, timeout, env)
        if code != 0:
            return [("BASELINE", c["id"], f"red on the clean tree (exit {code}): {out.strip()[-400:]}")]
        res.append(("ok", c["id"], f"clean tree green in {secs:.0f}s"))
        if outs is not None:
            outs[c["id"]] = out
        for m in c.get("mutants", []):
            name = f"{c['id']}/{m['id']}"
            try:
                apply(wt, m)
            except Stale as e:
                res.append(("STALE", name, str(e)))
                reset(wt, base)
                continue
            code, out, secs = sh(c["run"], wt, timeout, env)
            reset(wt, base)
            crashed = bool(CRASH.search(out)) and not m.get("crash_ok")
            expect = m.get("expect")
            caught = code != 0 and not crashed and (not expect or re.search(expect, out))
            if m.get("pending"):
                status = "KILLED" if caught else "known gap"
                detail = (f"now caught: drop 'pending' ({m['pending']})" if caught else
                          f"still survives, fix named: {m['pending']}")
            elif caught:
                status, detail = "ok", f"caught (exit {code}, {secs:.0f}s): {m['why']}"
            elif code != 0 and crashed:
                status, detail = "CRASHED", f"red only by crashing, not by the rule: {tail(out)}"
            elif code != 0:
                status, detail = "SURVIVED", f"red, but without the expected message /{expect}/: {tail(out)}"
            else:
                status, detail = "SURVIVED", f"stayed green: {m['why']}"
            res.append((status, name, detail))
            if verbose and status != "ok":
                print(out[-2000:], file=sys.stderr)
        for m in old or []:  # main's version of a case this tree changed or dropped
            name = f"{c['id']}/{m['id']}@main"
            try:
                apply(wt, m)
            except Stale as e:
                res.append(("retired", name, f"main's version no longer applies here ({e})"))
                reset(wt, base)
                continue
            code, out, secs = sh(c["run"], wt, timeout, env)
            reset(wt, base)
            crashed = bool(CRASH.search(out)) and not m.get("crash_ok")
            expect = m.get("expect")
            if code != 0 and not crashed and (not expect or re.search(expect, out)):
                res.append(("ok", name, "main's version is still caught here, so the change weakens nothing"))
            else:
                res.append(("WEAKENED", name, "main's version of this case now "
                            + ("crashes" if code and crashed else "survives") + f" here: {m.get('why', '')}"))
        return res
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=root, capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)
        subprocess.run(["git", "worktree", "prune"], cwd=root, capture_output=True)


def tail(out: str) -> str:
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    return (lines[-1] if lines else "(no output)")[:240]


BAD = {"SURVIVED", "CRASHED", "STALE", "BASELINE", "NOT WIRED", "UNLISTED", "KILLED", "CONFIG", "NO KNOWN-BAD",
       "WEAKENED", "DROPPED", "BASE"}


def guard(root: Path, cfg: dict, only: set[str] | None, static_only: bool, jobs: int, verbose: bool,
          base: dict | None = None) -> int:
    """base: load_base()'s answer for main. None only in the self-test's own fixtures."""
    rows = static(root, cfg)
    old: dict = {}
    if base is not None:
        if "error" in base:
            rows.append(("BASE", "-", base["error"] + ", so a known-bad case weakened in place cannot be ruled out"))
        else:
            old, gone = main_cases(cfg, base)
            for _, cid, src in gone:
                left = [s for s in json.loads(src) if root.joinpath(s).exists()]
                rows.append(("DROPPED", cid, f"on main but gone from checks.json while {', '.join(left)} remain")
                            if left else ("retired", cid, "on main, gone here along with its files"))
    for c in cfg["checks"]:
        if (not only or c["id"] in only) and skipped(root, c) and c.get("pending"):
            rows.append(("pending", c["id"], "needs " + ", ".join(missing(root, c)) + f": {c['pending']}"))
    if not static_only:
        by_id = {c["id"]: c for c in cfg["checks"]}
        want = set(only or by_id)
        while True:  # a check run through another needs that other's clean run as its proof
            more = {by_id[i]["wired_via"] for i in want if i in by_id and by_id[i].get("wired_via")} - want
            if not more:
                break
            want |= more
        todo = [c for c in cfg["checks"] if c["id"] in want]
        todo = [c for c in todo if not skipped(root, c)]
        outs: dict = {}
        with cf.ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
            for part in ex.map(lambda c: run_check(root, cfg, c, verbose, outs, old.get(c["id"])), todo):
                rows.extend(part)
        rows.extend(proof_problems(cfg, todo, outs))
    width = max([len(r[1]) for r in rows] + [10])
    for status, name, detail in rows:
        print(f"{status:<12} {name:<{width}}  {detail}")
    bad = [r for r in rows if r[0] in BAD]
    n_mut = sum(1 for r in rows if "/" in r[1])
    summary = (f"\n{len(cfg['checks'])} checks, {n_mut} known-bad cases run, "
               f"{sum(1 for r in rows if r[0] == 'known gap')} known gaps, "
               f"{sum(1 for r in rows if r[0] == 'pending')} checks pending, {len(bad)} problems")
    print(summary)
    step = os.environ.get("GITHUB_STEP_SUMMARY")
    if step:
        with open(step, "a") as fh:
            fh.write("## Mutation guard\n\n| status | check | detail |\n|---|---|---|\n")
            for status, name, detail in rows:
                fh.write(f"| {status} | `{name}` | {detail.replace('|', '/')} |\n")
            fh.write(summary + "\n")
    return 1 if bad else 0


def inventory(root: Path, cfg: dict) -> int:
    runs = workflow_runs(root, cfg.get("workflows", ".github/workflows"))
    by_id = {c["id"]: c for c in cfg["checks"]}
    print(f"{'check':<28} {'in CI':<6} {'known-bad':<9} run")
    for c in cfg["checks"]:
        ok, _ = wired(c, runs, by_id)
        live = len([m for m in c.get("mutants", []) if not m.get("pending")])
        gaps = len([m for m in c.get("mutants", []) if m.get("pending")])
        print(f"{c['id']:<28} {'yes' if ok else 'NO':<6} {live:<3}{('+' + str(gaps) + ' gap') if gaps else '':<6} {c['run']}")
    return 0


# ------------------------------------------------------------------ selftest

def selftest() -> int:
    """The guard's own known-bad cases: each planted problem must turn it red."""
    fails = 0
    tmp = Path(tempfile.mkdtemp(prefix="mg-self-"))
    try:
        repo = tmp / "r"
        (repo / ".github/workflows").mkdir(parents=True)
        (repo / "check_limit.py").write_text(
            "import sys\nLIMIT = 120\nv = int(open('data.txt').read())\n"
            "sys.exit(0 if v <= LIMIT else 1)\n")
        (repo / "check_other.py").write_text("import sys\nsys.exit(0)\n")
        (repo / "data.txt").write_text("100\n")
        (repo / "run_all.py").write_text(
            "import subprocess, sys\nr = subprocess.run([sys.executable, 'check_limit.py'])\n"
            "print(('ok    ' if r.returncode == 0 else 'FAIL  ') + 'limit check: its own cases')\n"
            "sys.exit(r.returncode)\n")
        wf = ("on:\n  pull_request:\njobs:\n  a:\n    steps:\n      - run: python3 check_limit.py\n"
              "      - run: python3 run_all.py\n"
              "      - run: python3 .github/mutation/mutation_guard.py\n")
        (repo / ".github/workflows/ci.yml").write_text(wf)
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@invalid", "commit", "-qm", "base"]):
            subprocess.run(["git", *args], cwd=repo, capture_output=True)

        good = {"id": "limit", "source": ["check_limit.py"], "run": "python3 check_limit.py",
                "mutants": [{"id": "over", "why": "121 is over the limit", "file": "data.txt", "write": "121\n"}]}
        disc = [{"glob": "check_*.py"}]
        exempt = [{"path": "check_other.py", "why": "not a check"}]

        def case(label, cfg, want_red, want_status=None, base=None):
            nonlocal fails
            import io
            import contextlib
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = guard(repo, cfg, None, False, 1, False, base)
            out = buf.getvalue()
            red = code != 0
            ok = red == want_red and (not want_status or re.search(rf"^{re.escape(want_status)}\b", out, re.M))
            print(f"{'ok  ' if ok else 'FAIL'}  {label}")
            if not ok:
                fails += 1
                print(out)

        base = {"discover": disc, "exempt": exempt, "checks": [good]}
        case("a check that catches its known-bad case is green", base, False)
        case("a mutant that changes nothing the check reads SURVIVES (red)",
             {**base, "checks": [{**good, "mutants": [{"id": "noop", "why": "x", "file": "data.txt", "write": "99\n"}]}]},
             True, "SURVIVED")
        case("loosening the rule in the check's own code is caught only if a case is over it",
             {**base, "checks": [{**good, "mutants": [{"id": "loose", "why": "limit 120 -> 1000",
                                  "file": "check_limit.py", "find": "LIMIT = 120", "replace": "LIMIT = 1000"}]}]},
             True, "SURVIVED")
        case("a mutant that only breaks Python is CRASHED, not a catch",
             {**base, "checks": [{**good, "mutants": [{"id": "boom", "why": "x", "file": "check_limit.py",
                                  "find": "LIMIT = 120", "replace": "LIMIT = = 120"}]}]}, True, "CRASHED")
        case("text the mutant edits is gone: STALE",
             {**base, "checks": [{**good, "mutants": [{"id": "gone", "why": "x", "file": "check_limit.py",
                                  "find": "LIMIT = 999", "replace": "LIMIT = 1"}]}]}, True, "STALE")
        case("a check no pull-request workflow runs: NOT WIRED",
             {**base, "checks": [{**good, "run": "python3 check_limit.py --strict"}]}, True, "NOT WIRED")
        case("a check-looking file with no entry: UNLISTED", {**base, "exempt": []}, True, "UNLISTED")
        case("a check red on the clean tree can't be judged: BASELINE",
             {**base, "checks": [{**good, "run": "python3 check_limit.py && false",
                                  "wired": "python3 check_limit.py"}]}, True, "BASELINE")
        case("a known gap that still survives is reported, not red",
             {**base, "checks": [{**good, "mutants": good["mutants"] + [
                 {"id": "gap", "why": "x", "file": "data.txt", "write": "50\n", "pending": "fix X"}]}]},
             False, "known gap")
        case("a known gap that is now caught is red until 'pending' is dropped (ratchet)",
             {**base, "checks": [{**good, "mutants": good["mutants"] + [
                 {"id": "gap", "why": "x", "file": "data.txt", "write": "500\n", "pending": "fix X"}]}]},
             True, "KILLED")
        case("a check whose only mutants are pending has NO KNOWN-BAD case",
             {**base, "checks": [{**good, "mutants": [{**good["mutants"][0], "pending": "x"}]}]}, True, "NO KNOWN-BAD")
        case("red with the wrong message doesn't count when 'expect' is set",
             {**base, "checks": [{**good, "mutants": [{**good["mutants"][0], "expect": "LIMIT EXCEEDED"}]}]},
             True, "SURVIVED")
        (repo / ".github/workflows/ci.yml").write_text(wf.replace("mutation_guard.py", "other.py"))
        case("the guard itself not in CI: NOT WIRED", base, True, "NOT WIRED")
        # Missing means red: text in a workflow is not a run.
        lim = "      - run: python3 check_limit.py\n"
        # The guard itself runs from its own plain workflow here, so each case is red for the check alone.
        (repo / ".github/workflows/guard.yml").write_text(
            "on: [pull_request]\njobs:\n  g:\n    steps:\n      - run: python3 .github/mutation/mutation_guard.py\n")
        for label, text in (
                ("the command only in a comment of the run script: NOT WIRED",
                 wf.replace(lim, "      - run: |\n          # python3 check_limit.py\n          true\n")),
                ("the command after a ';' in a comment line: NOT WIRED",
                 wf.replace(lim, "      - run: |\n          # see notes; python3 check_limit.py\n          true\n")),
                ("the step has an 'if:' that may skip it: NOT WIRED",
                 wf.replace(lim, "      - if: github.event_name == 'push'\n        run: python3 check_limit.py\n")),
                ("the step has continue-on-error: NOT WIRED",
                 wf.replace(lim, "      - run: python3 check_limit.py\n        continue-on-error: true\n")),
                ("the job has an 'if:' that may skip it: NOT WIRED",
                 wf.replace("  a:\n    steps:", "  a:\n    if: github.actor == 'x'\n    steps:")),
                ("a path filter that misses the check's source: NOT WIRED",
                 wf.replace("  pull_request:\n", "  pull_request:\n    paths: ['docs/**']\n")),
                ("a path filter whose later '!pattern' takes the source back out: NOT WIRED",
                 wf.replace("  pull_request:\n", "  pull_request:\n    paths: ['**', '!check_*.py']\n")),
                ("a paths-ignore that ignores the check's source: NOT WIRED",
                 wf.replace("  pull_request:\n", "  pull_request:\n    paths-ignore: ['check_limit.py']\n")),
                ("the job has continue-on-error: NOT WIRED",
                 wf.replace("  a:\n    steps:", "  a:\n    continue-on-error: true\n    steps:")),
                # Text is not a run (Grokbot H1): each of these holds the command's text, and none
                # turns the job red when the check is red.
                ("an '|| true' after the command swallows its exit code: NOT WIRED",
                 wf.replace(lim, "      - run: python3 check_limit.py || true\n")),
                ("an 'exit 0' before the command ends the script first: NOT WIRED",
                 wf.replace(lim, "      - run: |\n          exit 0\n          python3 check_limit.py\n")),
                ("the command only inside an echo: NOT WIRED",
                 wf.replace(lim, "      - run: echo \"python3 check_limit.py\"\n")),
                ("'set +e' before the command: NOT WIRED",
                 wf.replace(lim, "      - run: |\n          set +e\n          python3 check_limit.py\n")),
                ("the command inside an if block: NOT WIRED",
                 wf.replace(lim, "      - run: |\n          if [ -n \"$NEVER\" ]; then\n            python3 check_limit.py\n          fi\n")),
                ("the command as an if's condition: NOT WIRED",
                 wf.replace(lim, "      - run: if python3 check_limit.py; then echo ok; fi\n")),
                ("a step shell without exit-on-error: NOT WIRED",
                 wf.replace(lim, "      - shell: bash {0}\n        run: python3 check_limit.py\n")),
                ("a trigger that only fires for a branch that isn't main: NOT WIRED",
                 wf.replace("  pull_request:\n", "  pull_request:\n    branches: [no-such-branch]\n")),
                ("a trigger that only fires when a pull request closes: NOT WIRED",
                 wf.replace("  pull_request:\n", "  pull_request:\n    types: [closed]\n")),
                ("the job needs a job that never runs: NOT WIRED",
                 wf.replace("  a:\n    steps:", "  z:\n    if: false\n    steps:\n      - run: echo hi\n"
                            "  a:\n    needs: z\n    steps:"))):
            (repo / ".github/workflows/ci.yml").write_text(text)
            case(label, base, True, "NOT WIRED")
        (repo / ".github/workflows/ci.yml").write_text(
            wf.replace("  pull_request:\n", "  pull_request:\n    paths: ['check_*.py', 'data.txt', '.github/**']\n"))
        case("a path filter that covers every source file: wired, green", base, False)
        (repo / ".github/workflows/ci.yml").write_text(
            wf.replace("  pull_request:\n", "  pull_request:\n    types: [opened, synchronize]\n    branches: [main]\n")
              .replace(lim, "      - run: |\n          set -e\n          X=1 python3 check_limit.py | tee out.txt\n"
                            "          if [ -s out.txt ]; then echo done; fi\n")
              .replace("  a:\n    steps:", "  z:\n    steps:\n      - run: echo hi\n  a:\n    needs: z\n    steps:"))
        case("the command as a plain line after set -e, piped, after a job it needs: wired, green", base, False)
        (repo / ".github/workflows/ci.yml").write_text(
            wf.replace("  pull_request:\n", "  pull_request:\n    paths-ignore: ['docs/**']\n"))
        case("a paths-ignore that leaves the sources in: wired, green", base, False)
        (repo / ".github/workflows/guard.yml").unlink()
        (repo / ".github/workflows/ci.yml").write_text(wf)
        parent = {"id": "all", "source": ["run_all.py"], "run": "python3 run_all.py",
                  "mutants": [{"id": "over", "why": "121 is over", "file": "data.txt", "write": "121\n"}]}
        child = {**good, "run": "python3 check_limit.py --via", "wired_via": "all"}
        exempt2 = exempt + [{"path": "run_all.py", "why": "runner"}]
        case("wired_via without a wired_proof: CONFIG",
             {**base, "exempt": exempt2, "checks": [parent, child]}, True, "CONFIG")
        case("wired_via whose parent never prints the proof line: NOT WIRED",
             {**base, "exempt": exempt2, "checks": [parent, {**child, "wired_proof": "hiring check"}]}, True, "NOT WIRED")
        case("wired_via whose parent prints an ok line naming it: green",
             {**base, "exempt": exempt2, "checks": [parent, {**child, "wired_proof": "limit check"}]}, False)
        (repo / ".github/workflows/guard.yml").write_text(
            "on: [pull_request]\njobs:\n  g:\n    steps:\n      - run: python3 .github/mutation/mutation_guard.py\n")
        (repo / ".github/workflows/ci.yml").write_text(
            wf.replace("  pull_request:\n", "  pull_request:\n    paths: ['run_all.py', 'data.txt']\n"))
        case("wired_via whose parent's path filter misses the child's source: NOT WIRED",
             {**base, "exempt": exempt2, "checks": [parent, {**child, "wired_proof": "limit check"}]}, True, "NOT WIRED")
        (repo / ".github/workflows/guard.yml").unlink()
        (repo / ".github/workflows/ci.yml").write_text(wf)
        later = {"id": "later", "source": ["check_later.py"], "requires": ["check_later.py"],
                 "run": "python3 check_later.py", "mutants": [{"id": "m", "why": "x", "file": "data.txt", "write": "1\n"}]}
        case("a check whose file has not landed, with no 'pending' note: CONFIG (missing is red)",
             {**base, "checks": [good, later]}, True, "CONFIG")
        case("a check whose file has not landed, with a 'pending' note: shown as pending, not red",
             {**base, "checks": [good, {**later, "pending": "lands with the later PR"}]}, False, "pending")
        case("a check whose files have landed but still says 'pending': CONFIG",
             {**base, "checks": [{**good, "requires": ["check_limit.py"], "pending": "x"}]}, True, "CONFIG")
        # A known-bad case weakened in place (Grokbot H2): compared with main's version of the case.
        main = {"cfg": {"checks": [good]}}
        case("main's case unchanged here: green", base, False, base=main)
        case("main's case changed, and main's version is still caught here: green",
             {**base, "checks": [{**good, "mutants": [{**good["mutants"][0], "write": "500\n"}]}]}, False, base=main)
        (repo / "check_limit.py").write_text((repo / "check_limit.py").read_text().replace("LIMIT = 120", "LIMIT = 1000"))
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "commit", "-qam", "loosen"],
                       cwd=repo, capture_output=True)
        case("the rule loosened and its case swapped for a trivially red one: main's case survives, WEAKENED",
             {**base, "checks": [{**good, "mutants": [{**good["mutants"][0], "write": "5000\n"}]}]}, True, "WEAKENED",
             base=main)
        case("the rule loosened and its case dropped: WEAKENED",
             {**base, "checks": [{**good, "mutants": [{"id": "big", "why": "x", "file": "data.txt", "write": "5000\n"}]}]},
             True, "WEAKENED", base=main)
        subprocess.run(["git", "reset", "-q", "--hard", "HEAD~1"], cwd=repo, capture_output=True)
        case("main's case edits text that is gone here: retired, not red",
             base, False, "retired", base={"cfg": {"checks": [{**good, "mutants": good["mutants"] + [
                 {"id": "old", "why": "x", "file": "check_limit.py", "find": "LIMIT = 999", "replace": "LIMIT = 1"}]}]}})
        case("main's checks.json can't be read: BASE (missing is red)", base, True, "BASE", base={"error": "no main"})
        case("a check on main dropped while its file remains: DROPPED",
             base, True, "DROPPED", base={"cfg": {"checks": [good, {**good, "id": "limit-two"}]}})
        lb = load_base(repo, repo / "checks.json", "no-such-ref")
        print(f"{'ok  ' if 'error' in lb else 'FAIL'}  main that can't be found gives an error, not an empty list")
        fails += "error" not in lb
        before = (repo / "data.txt").read_text()
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            guard(repo, base, None, False, 1, False)
        if (repo / "data.txt").read_text() != before:
            fails += 1
            print("FAIL  the real checkout was edited")
        else:
            print("ok    the real checkout is never edited (mutants run in a worktree)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{fails} failed")
    return 1 if fails else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(HERE / "checks.json"))
    ap.add_argument("--root", default=None, help="repository root (default: the git top level)")
    ap.add_argument("--only", default="")
    ap.add_argument("--static", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--jobs", type=int, default=int(os.environ.get("MUTATION_JOBS", "2")))
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--base", default="HEAD^1", help="main, to compare known-bad cases with (default HEAD^1)")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    root = Path(a.root) if a.root else Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=HERE,
                                                           capture_output=True, text=True).stdout.strip())
    cfg = json.loads(Path(a.config).read_text())
    if a.list:
        return inventory(root, cfg)
    only = {x for x in a.only.split(",") if x} or None
    return guard(root, cfg, only, a.static, a.jobs, a.verbose, load_base(root, Path(a.config), a.base))


if __name__ == "__main__":
    sys.exit(main())
