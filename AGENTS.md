# Agent rules for this repository

## Ponytail v5.3.2, pinned

Agents that write code or build structure in this repository follow the pinned Ponytail rules in [`docs/ponytail-AGENTS.md`](docs/ponytail-AGENTS.md). Read that file before an edit. Those rules are binding for that work. This pointer does not replace them.

The copy is release tag v5.3.2 of <https://raw.githubusercontent.com/DietrichGebert/ponytail/v5.3.2/AGENTS.md>, under the MIT license, pinned on 2026-10-26. It is the same file as `docs/ponytail-AGENTS.md` in dalaun/dalaun (commit e4d1513, 2026-11-27). It is not a live copy. Updating it means a reviewed pull request that changes both repositories together.

A review of that pinned text found no instruction to send data out, install software, or disable checks.

Ponytail is a set of instructions, not a check. Nothing in this repository yet verifies that an agent read it or followed it. The checks that do gate a pull request are in `.github/mutation/`, `.github/team-score/` and `.github/lane/`, and Ponytail never overrides them: its "never cut" list keeps validation, error handling and security, and this repository's rule that missing means red still holds.

## Rules every agent follows here

These are short on purpose. Each names what enforces it. `.github/agent-rules/agent_rules_check.py` (run by keystone) proves this file, its pointers and the pinned Ponytail copy are present and unchanged. It proves presence, not obedience: no check can show an agent read them.

### Missing means red

A check that cannot find, read or run one of its inputs fails. An input that is absent, empty, stale, unspecific or from a job that did not run never counts as passing. Enforced by each check's own selftest and by `.github/mutation/`.

### Nothing private in this public repository

This repository and its Actions logs are public. No secret, key, token, personal email or phone number, and no real figure, name, address or account goes in a file, a commit message, or a pull request's title or body. Keystone runs `.github/privacy/privacy_check.py` on every commit of a pull request, with the private-term list from the repository secret `PRIVATE_TERMS`. A push publishes the branch before that runs, so check before you push: run `git config core.hooksPath .github/hooks` once per clone, with `PRIVATE_TERMS_FILE` naming the list, which is kept outside this repository.

### Lanes

An agent changes only agent-lane files (`.github/CODEOWNERS`, `.github/lane/README.md`). Never merge, approve, bypass or close a pull request, push to `main`, or change settings, rulesets or secrets. Enforced by `lane-guard` and the ruleset on `main`.

### A new check proves it can fail

A pull request that adds a check case shows that case red on a known-bad input before it counts. The verifier's report gives each new case a `KB:` line naming its red run, and `Verifier pass` refuses a pass without one (`.github/lane/verifier_pass.py`). `verifier_pass.py --kb-lines --pr N` prints the lines to fill in, and `--kb-check` tries a report before it is sent.

### What waits for Dalaun

Everything in his lane, anything that spends money, signs, or reaches a person outside this repository, and every answer to a move in `rehearsal/loop/NEXT-MOVES.md`.
