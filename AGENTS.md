# Agent rules for this repository

## Ponytail v5.3.2, pinned

Agents that write code or build structure in this repository follow the pinned Ponytail rules in [`docs/ponytail-AGENTS.md`](docs/ponytail-AGENTS.md). Read that file before an edit. Those rules are binding for that work. This pointer does not replace them.

The copy is release tag v5.3.2 of <https://raw.githubusercontent.com/DietrichGebert/ponytail/v5.3.2/AGENTS.md>, under the MIT license, pinned on 2026-10-26. It is the same file as `docs/ponytail-AGENTS.md` in dalaun/dalaun (commit e4d1513, 2026-11-27). It is not a live copy. Updating it means a reviewed pull request that changes both repositories together.

A review of that pinned text found no instruction to send data out, install software, or disable checks.

Ponytail is a set of instructions, not a check. Nothing in this repository yet verifies that an agent read it or followed it. The checks that do gate a pull request are in `.github/mutation/`, `.github/team-score/` and `.github/lane/`, and Ponytail never overrides them: its "never cut" list keeps validation, error handling and security, and this repository's rule that missing means red still holds.
