# Hand-off receipt (draft)

**Problem (findings ledger, 2026-12-01 ~10:29Z):** threads reported "ticket is on its shelf" while
Grokbot had not been told. Its shelf check runs at 9 AM and 6 PM Central, so a ticket could sit
~15 hours with nothing showing the wait, and Dalaun ended up carrying the message himself.

**Fix, in two halves:**

1. **The signal (agents, this repo).** An agent asks for a Grokbot check by adding the label
   `verify:grokbot` to the PR. The workflow opens an issue titled
   `GROKBOT TICKET T-PR<n>-<sha7>: verify #<n> at <sha7>` and posts the status `Grokbot receipt`
   = pending on that exact commit. The issue is opened by github-actions, not by Dalaun's account,
   so GitHub emails it to him as a watcher (GitHub doesn't email you about your own actions).
2. **The receipt (Grokbot).** Grokbot comments on the ticket, from its badge:
   `ACK T-PR<n>-<sha7> <sha7>`. Only then is the status green. A new push makes a new ticket.

**Under RULE-missing-means-red:** no ticket for this head = red (R1); an ACK for an older head or
written before the ticket doesn't count (R2); an ACK from Dalaun's account, another bot, or a
comment that doesn't name the ticket doesn't count (R3); a pending past its due time is red to every
reader even if the sweep never ran (R4). 13 cases in `--selftest`; 5 of 5 mutants caught.

**Thread reporting rule (now, no code needed):** a thread says a hand-off is *pending* until the
ACK exists, names when Grokbot will next look, and never says "filed" or "handed off" as if done.

## The one step that is Dalaun's (Grok's own settings)

At grok.com/automations, add an automation with an **email trigger**: subject contains
`GROKBOT TICKET`. Its prompt: "Open the GitHub issue named in this email's subject. Comment on it,
from your badge, exactly `ACK <ticket id> <sha7>` from the title. Then do the verification it asks."

Reported, not confirmed: email triggers need a SuperGrok plan, and Grok must be connected to the
Gmail inbox that gets GitHub's mail (blockchain.news, Jul 16 2026; MindStudio, Jul 19 2026; no
xAI page read). If email triggers aren't available, the fallback is more scheduled runs in the
same automation, and `DUE_HOURS` goes to the gap between runs plus one hour.

Until that automation exists, `DUE_HOURS` must be 16, or every ticket goes red by design.
