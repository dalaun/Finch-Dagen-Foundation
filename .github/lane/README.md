# Two lanes into main

**The rulebook** is one file, [approvals](approvals) (his lane): which paths ride the agent lane, which wait for him, and which may only grow. Its agent and owner lines must match [../CODEOWNERS](../CODEOWNERS) line for line, or the lane guard's own cases fail and everything waits for him.

**Agent lane** (merges itself): a pull request whose every file is an agent path in [approvals](approvals). Today that is the rehearsal loop's own work: `rehearsal/loop/BACKLOG.md`, `rehearsal/loop/score-ledger.csv` and `rehearsal/synthetic/` (the seeded synthetic year, its public benchmarks and the engine), except the answer-key facts.

**Dalaun's lane** (waits for him): every other file. That includes every check (validators, `tests/`, the pinned rehearsal checks, the lane guard), `rehearsal/loop/GOAL.md`, the ontology and shapes, `.github/` (workflows, CODEOWNERS), docs, and anything about real entities or trust documents. A new file anywhere is his lane until CODEOWNERS says otherwise.

## How a pull request moves

1. An agent opens a ready (not draft) pull request from a branch of this repository.
2. **Lane guard** (`lane-guard`, run from main by `pull_request_target`) reads the file list. Agent lane: it turns on auto-merge. Dalaun's lane: it turns auto-merge off and fails, with the reason.
3. **Keystone check** (`keystone`) runs every check on the pull request, including the pinned rehearsal checks and the ledger check.
4. **Verifier pass** (`Verifier pass`): an agent that did not write the pull request reruns the checks at the exact head commit, runs the rehearsal end to end, reads the diff, and records PASS, PASS+NOTES or FAIL on that commit (see "The verifier" below). Any new push leaves the new head with no verdict.
5. When all three are green, GitHub merges it (as github-actions). If any is red, missing or still running, nothing merges.
6. A Dalaun's-lane pull request shows a red lane guard on purpose. He reviews it and merges with his bypass, as before.

## The verifier

Green checks and a bot review are not a verdict (Lauren Tan's rule, from the note in his 00 Inbox, quoting her pstack playbook). The verdict has to come from an agent that did not write the code, and it has to name the commit being merged.

- **Verdicts:** `PASS`, `PASS+NOTES` (mergeable; the notes don't block) or `FAIL`. Only three things fail a pull request: a result a user of the rehearsal would get wrong, a failed check, or a shipped doc that is wrong. Anything else is a note.
- **What the verifier does, in this order:** (1) reruns every check at the head commit in a fresh checkout, (2) runs the rehearsal end to end the way he would use it and checks the result makes sense, (3) reads the diff for anything that games a check. Most of the time goes to (1) and (2), which are code; (3) is short. Her own finding: adversarial reviews are "mostly a waste of tokens", so a mistake a verifier keeps catching by reading should become a check.
- **Who:** the verdict is posted by the verifier app, `dalaun-finchdagen-verifier[bot]`, the only login in [verifiers](verifiers) (his lane). The agent that did the verifying is whoever dispatched the run; the script refuses if that account wrote or committed any of the pull request, and the verdict comment names it. No badge that writes pull requests is listed, because a listed login could post the status directly and skip the script's checks (the selftest fails if one is). Copilot and other review bots never count, even if listed.
- **How it is recorded:** the verifier dispatches [verifier-pass](../workflows/verifier-pass.yml) with its verdict and report. That workflow, from main, posts the commit status `Verifier pass` (`<VERDICT> <commit> by <badge>: <one line>`) under the verifier badge, and the report as a comment. The script refuses if the head moved, the badge or whoever dispatched it wrote any of the pull request, the report doesn't name the full commit, or (for a pass) `lane-guard` and `keystone` aren't green on that commit.
- **Why a commit status:** it belongs to one commit and has one current value, so a new push resets it, and an old red result can't block a later pass (the vault's PR 41 lesson about check reruns).
- **After the fact:** [lane-audit](../workflows/lane-audit.yml) runs daily (a github-actions merge starts no push workflow) and goes red if any merge not made by Dalaun lacked a valid pass. "Made by Dalaun" means GitHub's merge record shows his account with no app stamp. A merge pressed through the Claude app is an agent pressing merge and is red even with a pass; a merge with no record of who pressed it is red too. Red means: open a revert pull request for him.
- **Who verifies whom:** the foundation badge (`dalaun-finchdagen-claude[bot]`) writes the rehearsal loop's pull requests; the verifier app (`dalaun-finchdagen-verifier`, a different GitHub App) only posts verdicts and never writes code. One cheap pass per head is enough; a fresh full run only for new behavior.
- **Claude chat sessions' work:** every session is `dalaun` on GitHub, but GitHub stamps each pull request a session opens with Anthropic's Claude app (`performed_via_github_app`, app id 1236702). Nobody can type that stamp, so `verifier_pass.py` reads "dalaun + the Claude stamp" as a Claude session and "dalaun, no stamp" as Dalaun. It can't tell one session from another, so a verifier run asked for as `dalaun` is refused on a session's pull request (it might be the session that wrote it). Instead, anyone starts **Verifier run (foundation badge)** ([verifier-run.yml](../workflows/verifier-run.yml)) with the pull request's number: the badge, which wrote none of it, verifies it, and the verifier app posts the verdict. Two identities check each other: the badge verifies sessions' work, a session verifies the badge's. A label, a commit trailer or words in the description never count as "agent work"; only GitHub's stamp does.

## Why the line sits where it does

An agent that could edit its own checks could make anything pass. So the agent lane holds the work and Dalaun's lane holds everything that judges the work:

- **Checks inside agent files only grow:** `selftest()` in `rehearsal_run.py`, `main()` (with `--check`) in `synthetic_year.py` and `selftest()` in `grantor_check.py` (the non-grantor check's own cases, added 2026-11-24) are check code inside the agent lane, each a `grows-only` line in [approvals](approvals). The lane guard lets an agent add lines there, but changing or removing any existing line is his lane. Adding a stricter check rides the lane; loosening one waits for him.
- **The pinned checks** (`tests/rehearsal/pinned_checks.py`) are the floor: 2026 tax figures from Rev. Proc. 2025-32, the structure answer key SK1-SK14, name invariance, and w = 0. The engine's own selftest can grow; the floor moves only with his review.
- **The ledger check** (`tests/rehearsal/check_ledger.py`): the newest ledger rows must be exactly what this commit's engine computes, so a score cannot be typed in. The lane guard adds that earlier rows are never rewritten.
- **The guard runs from main**, so a pull request cannot change the rules it is judged by.
- **Forks never ride the lane**: this repository is public, so a stranger's pull request always waits for Dalaun.

## What it cannot stop

Agent sessions that push as Dalaun's GitHub account are admins: GitHub lets them do anything he can, including his bypass. The lane now tells their pull requests and merges from his by GitHub's Claude-app stamp, and the audit reds a merge a session pressed, but only after the fact: nothing on GitHub stops an admin account from pressing merge. The foundation badge (PR 20) cannot bypass at all. The audit also still trusts a stamp-free merge as his; if GitHub ever stopped stamping app merges, a session's merge would read as his (the selftest pins today's record shape, read on PRs 113 and 122). An engine change could also game a check by special-casing its inputs; that is what the verifier's read of the diff is for. "Only grows" is a text check: a verifier still has to read what a new line does.

## The settings that switch it on (his, once)

1. **Settings → General → Pull Requests:** tick **Allow auto-merge**.
2. **Settings → Rules → Rulesets → main: owner merges:** untick **Restrict updates**; tick **Require status checks to pass** and add `lane-guard`, `keystone` and `Verifier pass`. For `Verifier pass`, set its source to the `dalaun-finchdagen-verifier` app, so a status from any other login can't satisfy it. Keep the Repository admin bypass.
3. **Settings → Environments → New environment `verifier`:** limit deployment branches to `main`; add variable `VERIFIER_APP_ID` and secret `VERIFIER_APP_KEY` for the verifier app `dalaun-finchdagen-verifier` (not the foundation badge), installed on this repository only, with **Commit statuses**, **Pull requests** and **Issues: read and write** and nothing else (GitHub posts a pull request comment through its issues API, so the report comment needs Issues; on runs of 2026-11-24 the comment still failed with HTTP 403 while the status posted, which points to Pull requests missing from the installation. The script now prints the permission GitHub asks for. After changing a permission, accept the update on the app's installation page). Its bot login, `dalaun-finchdagen-verifier[bot]`, is the one line in [verifiers](verifiers).

Undo: reverse either step. With auto-merge off, nothing merges itself and every pull request waits for him again.
