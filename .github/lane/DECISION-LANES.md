# Decision lanes: what merges on green, and what waits for the owner

Status: DRAFT, 2026-12-01. Not in force. Opens as a pull request only after the
gate and guard fix (missing-means-red) is merged by the owner. Until then a
skipped check can still read as a pass, so no path moves into the agent lane.

This file is the reasoning behind [approvals](approvals) and [../CODEOWNERS](../CODEOWNERS).
It changes neither. Path changes it proposes are listed at the end for the
owner to apply in those two files, which must mirror each other.

Written general: it holds for any repo, vault or loop the owner runs.

## Why

The owner's sign-off is the scarce resource, the way an engineer's stamp is.
Agents are cheap; a signature carries liability. So a decision reaches the
owner only when it needs judgment or liability, never by default.

Source for the agent-merge idea: Lauren Tan, interview transcript pasted
2026-11-26 (channel files, sources/lauren-tan-interview-transcript.md):
- part 6: "how do I get to the point where my agent can merge its own code?"
- part 10: "verification plus the environment ... allow me to step away and say,
  agents, go off and merge your thing. I'll review it in the morning by looking
  at my commit history."
- part 11: one-way doors: "it all comes back ... to the quality of the
  verification", and "not all domains are verifiable."

Legal and tax conclusions are not verifiable by a program. They are the
one-way door here and stay with the owner and counsel however good the checks get.

## Agent lane: merges itself when ALL five hold

1. REVERSIBLE: one revert undoes it fully (no history rewrite, no delete, no
   message or booking that left the project).
2. INSIDE: it stays inside the project: synthetic data, the private vault,
   the private store. Nothing public, nothing about real people or real money.
3. CHECKED: every check that judges it follows RULE-missing-means-red (present,
   fresh, specific, ran), with known-bad cases R1-R4.
4. VERIFIED: an agent that did not write it records PASS or PASS+NOTES on that
   exact commit (Verifier pass).
5. NOT THE JUDGE: it changes nothing that judges work (checks, workflows, lane
   files, settings, answer keys), except adding a stricter case to a grows-only part.

## Owner's sign-off: ANY one is enough

- money, accounts, payments, banks;
- legal, tax, counsel, signing, filing;
- public or outside the project: public repo history, posts, mail, booking;
- household or private facts;
- workflows, settings, permissions, lane files, required checks, check loosening;
- anything one revert can't undo.

## Routing rules (so asks don't land on the owner by default)

R-SPLIT  A pull request that mixes lanes goes back to its author to split
         before it reaches the owner. Content never waits on a check file.
R-DEFAULT A pick inside the rehearsal (synthetic sizing, scenario choice) comes
         with a default; the agent takes it, labels it ASSUMPTION, and the
         owner can override later. (Owner, 2026-11-23: the rehearsal is
         non-consequential and must not wait on him.)
R-FETCH  A page an agent can't open goes to the page-fetch agent first; the
         owner gets it only if that agent fails too.
R-EXPIRE An offer the owner didn't answer in 7 days expires; it is not an ask.
R-BATCH  Closes (mark a task done, merge a stale draft in the owner's lane)
         reach the owner as one batch, not one ask each.
R-AUTHOR Work written under the owner's own account can't be verified
         independently; move it under an agent badge before asking for a merge.
R-AFTER  For the agent lane, the owner reviews after the merge by sampling,
         and lane-audit goes red on any merge without a valid Verifier pass.
         A mistake two agents repeat becomes a check (fix the kitchen, not the cook).

## Proposed path changes (owner applies, after the gate fix merges)

Finch-Dagen: none yet beyond today's lane. Candidates once the badge carries
Claude chat work (PR 120): rehearsal/synthetic/ already rides; keep checks,
answer keys and .github/ in the owner's lane. Move rehearsal/synthetic/scorecard.py
INTO the owner's lane (finding (i), 2026-12-01): a grader can't vouch for itself.

obsidian-vault (owner said yes 2026-12-01 to landing notes in the agent lane):
add the landing notes folder for Finch-Dagen as an agent path, on two
conditions: Mutation guard is a required check on vault main, and the landing
check (fail closed, shrinking baseline) is on main (vault PR 68).

## Settings that stay the owner's

Required checks (Team score, Mutation guard on both repos), auto-merge, rulesets,
app permissions, removing the Copilot reviewer app. Fix the fail-closed BASELINE
timeout (855 s on 2026-12-01) before making Mutation guard required, or a slow
check blocks every pull request.
