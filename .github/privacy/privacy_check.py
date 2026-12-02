#!/usr/bin/env python3
"""Privacy check: nothing private lands in this public repository.

This repository is public, and so are its Actions logs. Its rules (AGENTS.md,
rehearsal/loop/DAILY-RUN.md) say the founder's real figures and household facts
never go in it. Until now that was an instruction only. This check makes it a
gate, the way the vault's secrets and contact-details checks do for the vault.

Three kinds of hit, each printed as file, line and rule, never the value:

  secret          a password, key or token shape (the vault's secrets rules)
  contact         an email address or phone number
  private-term    a term from Dalaun's private list (PRIVATE_TERMS)

The private list is not in this repository, because a list of private terms in
a public repository is itself a leak. It is a repository secret, PRIVATE_TERMS,
one term per line, matched without regard to case and on word edges. A term is
printed by its number on the list, never by its text.

Missing means red: in CI (--require-terms) an unset or empty list is red, not
"nothing found". A fork's pull request gets no secrets, so it is red too, and
waits for Dalaun as every fork already does.

The scan also reads file names, and in pull-request mode the pull request's
title and body (they are public too), and it requires .env to be ignored by git.

A check on GitHub runs after the push, and in a public repository the push has
already published the branch. So this check also runs before the push, from
.github/hooks/pre-push, wherever an agent works (git config core.hooksPath
.github/hooks). CI is the backstop that catches an agent that skipped it.

  privacy_check.py --diff BASE --head SHA --require-terms
      pull request: lines added since BASE, plus each commit in BASE..SHA and its message
  .github/hooks/pre-push                          the same before a push, on an agent's machine
  privacy_check.py --require-terms               every tracked file (push, by hand)
  privacy_check.py --terms-file PATH ...         a local run with the list in a file
  privacy_check.py --selftest

A line that is a deliberate example can carry `privacy-check: allow`. The
reviewer sees it. It does not silence a private term: those are never allowed.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ALLOW = "privacy-check: allow"

# The vault's secrets rules (obsidian-vault .github/scripts/secrets_check.py),
# kept to the shapes that never need judgment.
SECRET_RULES = [
    ("secret", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("secret", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("secret", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}")),
    ("secret", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("secret", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("secret", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("secret", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("secret", re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^@\s/]{6,}@")),
]
SECRET_VALUE = re.compile(
    r"(?i)\b[\w-]*(?:password|passwd|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|auth[_-]?token)\b"
    r"[\"'`]?\s*[:=]\s*[\"'`]?([^\s\"'`|,;]+)")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
SAFE_EMAIL = re.compile(r"@(?:example\.(?:com|org|net)|users\.noreply\.github\.com|anthropic\.com)$", re.I)
PHONE = re.compile(r"(?<![\w/#.-])(?:\+?1[ .-]?)?\(?[2-9]\d{2}\)?[ .-]\d{3}[ .-]\d{4}(?![\w-])")


def placeholder(v: str) -> bool:
    v = v.strip().strip("`'\".,;:)(")
    return (len(v) < 8 or v[0] in "$<{%[(*" or v.startswith(("os.environ", "process.env", "secrets."))
            or bool(re.fullmatch(r"[A-Z][A-Z0-9_]+", v)) or "..." in v or "***" in v)


def load_terms(text: str) -> list:
    """One term per line; blank lines and lines starting with # are skipped."""
    return [t.strip() for t in text.splitlines() if t.strip() and not t.strip().startswith("#")]


def term_patterns(terms: list) -> list:
    """Whole words, any case. The gaps inside a term also match a dash, underscore or dot, so
    'Riverbend Lane' is found in a file named riverbend-lane-notes.md."""
    return [re.compile(r"(?<![^\W_])" + r"[\s_.-]+".join(map(re.escape, t.split())) + r"(?![^\W_])", re.I)
            for t in terms]


def hits_in(line: str, terms: list) -> list:
    out = [f"private-term #{i}" for i, rx in enumerate(terms, 1) if rx.search(line)]
    if ALLOW in line:
        return out
    out += [name for name, rx in SECRET_RULES if rx.search(line)]
    out += ["secret" for m in SECRET_VALUE.finditer(line) if not placeholder(m.group(1))]
    out += ["contact (email)" for m in EMAIL.finditer(line) if not SAFE_EMAIL.search(m.group(0))]
    out += ["contact (phone)" for _ in PHONE.finditer(line)]
    return sorted(set(out))


def git(*args: str, cwd: str | None = None) -> str:
    return subprocess.check_output(["git", *args], cwd=cwd, text=True, errors="replace")


def added_lines(base: str, cwd: str | None = None):
    """(file, line number, text) for every line added since base."""
    out = git("diff", "--unified=0", "--no-color", "--no-renames", base, "--", ".", cwd=cwd)
    f, n = None, 0
    for raw in out.splitlines():
        if raw.startswith("+++ "):
            f = raw[6:] if raw.startswith("+++ b/") else None
        elif raw.startswith("@@"):
            n = int(re.search(r"\+(\d+)", raw).group(1))
        elif raw.startswith("+") and f:
            yield f, n, raw[1:]
            n += 1


def commit_lines(base: str, head: str = "HEAD", cwd: str | None = None):
    """Every commit in base..head, one at a time: its message and the lines it adds. A term added in
    one commit and removed in the next never reaches the final diff, but the branch already
    published it, so each commit is read on its own."""
    for c in git("rev-list", "--no-merges", f"{base}..{head}", cwd=cwd).split():
        tag = c[:12]
        for i, line in enumerate(git("show", "-s", "--format=%B", c, cwd=cwd).splitlines(), 1):
            yield f"(commit {tag} message)", i, line
        f, n = None, 0
        for raw in git("show", "--format=", "--unified=0", "--no-color", "--no-renames", c, cwd=cwd).splitlines():
            if raw.startswith("+++ "):
                f = raw[6:] if raw.startswith("+++ b/") else None
            elif raw.startswith("@@"):
                n = int(re.search(r"\+(\d+)", raw).group(1))
            elif raw.startswith("+") and f:
                yield f"{f} (commit {tag})", n, raw[1:]
                n += 1


def all_lines(cwd: str | None = None):
    for f in git("ls-files", "-z", cwd=cwd).split("\0"):
        if not f:
            continue
        try:
            data = (Path(cwd or ".") / f).read_bytes()
        except OSError:
            yield f, 0, None  # unreadable: reported, never skipped
            continue
        if b"\0" in data[:8000]:
            continue  # binary
        for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            yield f, n, line


def changed_names(base: str | None, cwd: str | None = None) -> list:
    if base:
        return [f for f in git("diff", "--name-only", "--diff-filter=ACMR", base, cwd=cwd).splitlines() if f]
    return [f for f in git("ls-files", cwd=cwd).splitlines() if f]


def env_ignored(cwd: str | None = None) -> bool:
    return subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=cwd).returncode == 0


def pr_text() -> list:
    """The pull request's title and body, from the Actions event file, if this is one."""
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not Path(path).exists():
        return []
    pr = json.loads(Path(path).read_text()).get("pull_request") or {}
    return [("(pull request title)", 1, pr.get("title") or "")] + [
        ("(pull request body)", i, line) for i, line in enumerate((pr.get("body") or "").splitlines(), 1)]


def scan(base: str | None, terms_text: str | None, require_terms: bool, cwd: str | None = None,
         extra: list | None = None, head: str | None = None) -> list:
    problems = []
    terms = load_terms(terms_text or "")
    if require_terms and not terms:
        problems.append(("PRIVATE_TERMS", 0, "the private-term list is missing or empty, so nothing private "
                         "was checked (missing means red). Set the repository secret PRIVATE_TERMS, or pass "
                         "--terms-file for a local run"))
    pats = term_patterns(terms)
    if not env_ignored(cwd):
        problems.append((".gitignore", 0, ".env is not ignored by git, so a local settings file could be committed"))
    for f in changed_names(base, cwd):
        for h in hits_in(f, pats):
            if h.startswith("private-term"):
                problems.append((f, 0, h + " in the file's name"))
    rows = list(added_lines(base, cwd) if base else all_lines(cwd)) + list(extra or [])
    if base:
        rows += list(commit_lines(base, head or "HEAD", cwd))
    for f, n, line in rows:
        if line is None:
            problems.append((f, 0, "could not be read, so it was not checked"))
            continue
        for h in hits_in(line, pats):
            problems.append((f, n, h))
    return problems


def selftest() -> int:
    fails = 0

    def ok(cond, msg):
        nonlocal fails
        print(("ok    " if cond else "FAIL  ") + msg)
        fails += not cond

    pats = term_patterns(load_terms("# comment\nRiverbend Lane\nZorblax\n\n"))
    ok(hits_in("lives on riverbend lane now", pats) == ["private-term #1"], "a private term, any case: red, by number")
    ok(hits_in("Zorblaxian is a different word", pats) == [], "a term inside a longer word: not a hit")
    ok(hits_in("ZORBLAX", pats) == ["private-term #2"], "a whole private term in capitals: red")
    ok(hits_in("notes/riverbend_lane.md", pats) == ["private-term #1"], "a term spelled with underscores in a path: red")
    ok(hits_in("Riverbend Lane " + ALLOW, pats) == ["private-term #1"], "the allow marker never silences a private term")
    ok(load_terms("# only a comment\n\n") == [], "a list of only comments is empty")
    tok = "ghp_" + "a1B2" * 9
    ok("secret" in hits_in(f"token {tok}", []), "a GitHub token shape: red")
    ok("secret" in hits_in("api_key = " + "q8Zr!x2Lp0vW", []), "a key with a real-looking value: red")
    ok(hits_in("api_key = ${FINCH_API_KEY}", []) == [], "a key set to a setting's name: not a hit")
    ok(hits_in("password: PRIVATE_TERMS", []) == [], "a setting's name in capitals: not a hit")
    ok(hits_in("write to someone" + "@gmail.com today", []) == ["contact (email)"], "a personal email: red")
    ok(hits_in("Co-Authored-By: Claude <noreply@anthropic.com>", []) == [], "a no-reply address: not a hit")
    ok(hits_in("call (312) 555" + "-0142 after six", []) == ["contact (phone)"], "a phone number: red")
    ok(hits_in("IRC 2503(b) and 4941(d)(2)(E); Rev. Proc. 2025-32", []) == [], "statute and revenue procedure cites: not a hit")
    ok(hits_in("someone" + "@gmail.com " + ALLOW, []) == [], "the allow marker covers a deliberate example address")

    with tempfile.TemporaryDirectory() as d:
        def sh(*a):
            subprocess.run(["git", *a], cwd=d, check=True, capture_output=True)
        sh("init", "-q")
        sh("config", "user.email", "t@example.com")
        sh("config", "user.name", "t")
        Path(d, ".gitignore").write_text(".env\n")
        Path(d, "a.md").write_text("plain words\n")
        sh("add", ".")
        sh("commit", "-qm", "base")
        base = git("rev-parse", "HEAD", cwd=d).strip()
        terms = "Riverbend Lane\n"
        ok(scan(base, terms, True, d) == [], "nothing added, list present, .env ignored: green")
        got = scan(base, None, True, d)
        ok(len(got) == 1 and got[0][0] == "PRIVATE_TERMS", "list missing in CI mode: red (missing means red)")
        ok(any(f == "PRIVATE_TERMS" for f, _, _ in scan(base, "# just a comment\n", True, d)), "list of only comments: red")
        ok(scan(base, None, False, d) == [], "list missing in a local secrets-only run: allowed, nothing else found")
        Path(d, "a.md").write_text("plain words\nwe met on Riverbend Lane\n")
        got = scan(base, terms, True, d)
        ok([(f, n, h) for f, n, h in got] == [("a.md", 2, "private-term #1")], "an added line with a private term: red, file and line")
        Path(d, "a.md").write_text("plain words\n")
        Path(d, "riverbend-lane-notes.md").write_text("nothing here\n")
        sh("add", ".")
        ok(any("file's name" in h for _, _, h in scan(base, terms, True, d)), "a private term in a new file's name: red")
        sh("rm", "-q", "--cached", "riverbend-lane-notes.md")
        Path(d, "riverbend-lane-notes.md").unlink()
        Path(d, ".gitignore").write_text("__pycache__/\n")
        ok(any(f == ".gitignore" for f, _, _ in scan(base, terms, True, d)), ".env not ignored: red")
        Path(d, ".gitignore").write_text(".env\n")
        sh("commit", "-q", "--allow-empty", "-am", "mid")
        Path(d, "old.md").write_text("Riverbend Lane\n")
        sh("add", ".")
        sh("commit", "-qm", "leak")
        head = git("rev-parse", "HEAD", cwd=d).strip()
        ok(scan(head, terms, True, d) == [], "a pull request that adds nothing private: green even if main has a hit")
        ok(any(h == "private-term #1" for _, _, h in scan(None, terms, True, d)), "the full scan finds a hit already on main: red")
        Path(d, "b.md").write_text("we met on Riverbend Lane\n")
        sh("add", ".")
        sh("commit", "-qm", "add")
        Path(d, "b.md").write_text("we met\n")
        sh("commit", "-qam", "take it back out")
        got = scan(head, terms, True, d)
        ok(any(f.startswith("b.md (commit") for f, _, _ in got),
           "a term added in one commit and removed in the next: still red (the branch published it)")
        sh("commit", "-q", "--allow-empty", "-m", "notes from Riverbend Lane")
        ok(any("message" in f for f, _, _ in scan(head, terms, True, d)), "a private term in a commit message: red")
        body = [("(pull request body)", 3, "the address is Riverbend Lane")]
        ok(any(f == "(pull request body)" for f, _, _ in scan(head, terms, True, d, body)), "a private term in the pull request's body: red")

    print(f"\n{fails} failed")
    return 1 if fails else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--diff", metavar="BASE", help="scan lines added since BASE, and every commit since BASE "
                    "with its message (pull-request and pre-push mode)")
    ap.add_argument("--head", default="HEAD", help="last commit of the range for --diff (default HEAD)")
    ap.add_argument("--require-terms", action="store_true", help="red when the private-term list is missing or empty")
    ap.add_argument("--terms-file", help="read the private-term list from a file instead of PRIVATE_TERMS")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    terms = Path(a.terms_file).read_text() if a.terms_file else os.environ.get("PRIVATE_TERMS", "")
    problems = scan(a.diff, terms, a.require_terms, extra=pr_text() if a.diff else [], head=a.head)
    n_terms = len(load_terms(terms))
    if problems:
        print("Privacy check: RED. Values are never printed.")
        for f, n, why in problems:
            print(f"  {f}{':' + str(n) if n else ''}  {why}")
        print(f"\n{len(problems)} problem(s). This repository and its logs are public: remove the text "
              "(or, for a deliberate example of a secret shape, mark the line 'privacy-check: allow').")
        return 1
    scope = f"lines added since {a.diff[:12]}" if a.diff else "every tracked file"
    print(f"ok    privacy check: {scope}, {n_terms} private term(s), no secret, contact detail or private term")
    return 0


if __name__ == "__main__":
    sys.exit(main())
