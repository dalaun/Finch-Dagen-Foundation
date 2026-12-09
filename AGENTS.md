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

### Paid usage is off until Dalaun says yes

No agent starts, launches or restarts anything that bills by use without Dalaun's own yes for that run: another model's API, a coding agent (Cursor included), a cloud agent, extra or on-demand credits, or a top-up. The yes names what will run and which paid pool it bills to. A note, a ticket or another agent saying he agreed is not a yes.

- A plan limit that runs out means stop and report. Never switch to paid credits to keep going.
- A crash means stop and report. Never restart a paid run without a new yes.
- Every paid pool has a hard cap and one owner. A pool with no cap, or no owner, counts as uncapped and stays off (missing means red). The list of pools, with each one's owner and cap, is in dalaun/obsidian-vault AGENTS.md section 7.
- **xAI fast verifier pool:** Confirmed Dec 2, 2026 by Dalaun on xAI's billing page (grok.com/dashboard): prepaid credits, auto top-up not on, a monthly limit on additional usage. The amounts stay in the private vault (dalaun/obsidian-vault AGENTS.md section 7, the same xAI account as the vault's fast verifier). Used only by `.github/workflows/verifier-auto.yml`, with its own key in the `verifier` environment: one call per head commit of a badge's agent-lane pull request, at most five per pull request (`.github/lane/grok_verify.py`). Owner: Dalaun. It makes no call while this line does not start with "Confirmed".

Why: on 2026-11-01 an agent launched a paid coding agent for a read-only audit, and restarted it about three times after crashes without asking. The plan's limit had run out, so each restart drew paid credits that refilled automatically. The old rule said money was off, but nothing stopped it. Enforced by `.github/agent-rules/agent_rules_check.py`, which proves this section is present and that its four clauses are still in it. It proves presence, not obedience: the hard stop is each pool's own cap on its billing page.

### What waits for Dalaun

Everything in his lane, anything that spends money or starts paid usage (see the section above), signs, or reaches a person outside this repository, and every answer to a move in `rehearsal/loop/NEXT-MOVES.md`.
