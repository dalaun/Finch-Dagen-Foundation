# Team-score gate: a pull request may not lower a team score

A pull request can pass every one of its own checks and still leave the team
worse off. Pull request 114 did that: every check green, while the lawyer-packet
score fell. Think of a relay team: a runner who keeps their own form perfect but
drops the baton has still lost the race. This gate grades each pull request on
the team's result.

On every pull request, `.github/workflows/team-score.yml` measures each team
score twice, on main and on main with the pull request merged in, prints both,
and goes red if any score went down.

| Team score | Measured by | Counts as a drop |
|---|---|---|
| Lawyer packet | `tests/rehearsal/packet_scorecard.py` | a PK criterion that passed on main fails; fewer criteria pass; fewer questions traced; fewer top-tier questions traced |
| Rehearsal scorecard | `rehearsal/synthetic/scorecard.py` | an SC criterion that passed on main fails; fewer pass |
| Known-bad cases | `.github/mutation/checks.json` | any check has fewer known-bad cases; fewer in total |
| Self-test cases | every self-test that checks.json lists | fewer of its cases pass |

The graders, and the list of self-tests, always come from main. A pull request
that loosens a grader is still scored by main's grader, so it cannot raise its
own score that way. Quotes are not re-read here; keystone re-reads them on every
pull request.

## When a drop is intended

The owner adds the label `team-score-drop-ok` and a line to the pull request
body:

```
Team score drop: <why the drop is right>
```

The label counts only when the owner added it, and a new push takes it off, so
the OK covers the commit the owner looked at and nothing pushed after it.
Anything the gate cannot measure stays red, with or without the label.

```
python3 .github/team-score/team_score.py --before MAIN_DIR --after PR_DIR
python3 .github/team-score/team_score.py --selftest
```

The self-test builds a known-bad pull request that lowers one score of each kind
and loosens its own copy of the packet grader, and checks that the gate names
every drop. The mutation guard (`.github/mutation/checks.json`, entry
`team-score`) checks that the self-test itself can fail.
