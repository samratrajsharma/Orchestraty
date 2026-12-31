# Know what the agents did

Notes keep parallel sessions from breaking each other's work while they work. These commands answer the questions that come after: why a note came, which branch to review first, the order to merge in, who made a line, and what happened while you were away. Each one answers from what the record holds and git has, and changes neither. None makes a network call, runs a model or uses randomness: the same record and git give the same answer.

| Command | The question it answers | Its page |
| --- | --- | --- |
| `orch why` | Why did this note come, and what would settle it? | [why.md](why.md) |
| `orch review` | Which open branch should I review first, and why? | [review.md](review.md) |
| `orch merge-plan` | In what order do I merge the open branches, and what do I check after each? | [merge-plan.md](merge-plan.md) |
| `orch brief` | What goes in this branch's pull request description? | [brief.md](brief.md) |
| `orch blame` | Which session, agent and task made this line, or changed this function's contract? | [blame.md](blame.md) |
| `orch trail` | What did each agent do, session by session? | [trail.md](trail.md) |
| `orch digest` | What happened between the sessions yesterday, and what is still open? | [digest.md](digest.md) |
| `orch stats` | Do we review in the order given, and do branches merge sooner? | [the README](../README.md#measuring-daily-use) |

Each takes `--json`, with a schema number and times in UTC. They show paths, functions, contracts, rule ids, sessions, agents, branches, commit ids and times. They never show a prompt, a file's contents, a diff, a commit message, a command or a tool's output, and they name sessions, agents and branches, never authors. A task line (`orch team task`) is your own words: it shows in a terminal and in the dashboard; a teammate's goes into `--json` only with `--with-lines`.

## orch why

Why did this note come? The rule and why it has its strength, the change, the two sessions, where they meet, what happened since, what would settle it, and how to label it.

```text
$ orch why 1
#1  O3 strong, open: a.py::charge -> c.py

What was found
  O3, a breaking change used in a file another session is changing: one session made a breaking change to a function or class, and a file another session is changing uses it.
The change
  charge in a.py: modified, its contract breaking (parameter amount renamed to total).
The sessions
  made the change: feat-a, a Claude Code session here, live
  is affected: feat-b, a Codex session here, live
Where they meet
  c.py:5  in use, in the copy of feat-b
What would settle it
  Update these calls in c.py (passing it by position works with both forms). Or merge feat-a first: feat-b uses charge in a.py, which feat-a changed.
How to label it
  orch label 1 real|harmless|false [--why "..."]
```

`orch why` alone explains the newest open findings of the repository you are in. It takes the numbers `orch findings` gives, or a finding's key.

## orch review

Which open branch should I review first? The open branches of the repository, the highest review risk first, each with the facts behind its place: its breaking changes and how many places call them, the changed functions no test calls, the findings it shares with other branches, its size, and the branches built on it.

```text
$ orch review
Open branches in shop, highest review risk first (the default branch: origin/main):

1. feat/drop-currency  risk 42
   2 breaking changes with 4 callers; overlaps asha's feat/refunds on charge() (strong); 2 changed functions no test calls
```

## orch merge-plan

In what order do I merge? Every open branch in steps: a branch built on another comes after it, one that changes what another uses comes before it, and two that each need the other are one step. Each step says what to run after it and which later branches to update. It advises; you merge.

```text
$ orch merge-plan --short
1. feat/pay
2. feat/cart, together with fix/tax (or agree first)
2. fix/tax, together with feat/cart (or agree first)
```

## orch brief

What goes in the pull request? One branch in Markdown, under 40 lines: its place in the merge plan, the sessions that made its commits, what it changes, its overlaps with the other open branches and how each was settled, and what is still open. Every line names its source. It prints; it posts nothing.

```markdown
## Brief of `feat/refunds`
In `shop`: 2 commits from its base `19f6fa47` to its tip `4a93d5e0`, 2 files, +3 -1 lines; from the record and git at 2026-12-26 16:58 UTC.
In the merge plan: step 1 of 3, first; then update `fix/tax` before it merges.

### Made by
- session `3f9c2a1b`, Claude Code here, live: 1 commit, `a72d2a33`; ticket `PAY-12`
```

## orch blame

Who made this line? From a line, a range of lines or a function's contract back to the session, the agent and the branch that made it, also after a rebase, a cherry-pick or a squash merge. With `share.commits: pushed` in the team policy, a teammate's commits are named too (see [team-commits.md](team-commits.md)).

```text
$ orch blame src/pay.py:13-30
src/pay.py, lines 13-30, on feat/refunds:
  13-30  a8fccfa21288

a8fccfa21288 (Wed 23 Dec 2026 10:15): feat/refunds (Claude Code, session 3f9c2a1b), made in its worktree
```

## orch trail

What did each agent do? The sessions of the repository active in the last 24 hours, each told whole: when, its files and contract changes, its commits, its notes and findings, and when its branch was ready and merged. `orch trail --session` tells one session's story in time order.

```text
$ orch trail
Trail of the last 24 hours, since Sat 2 May 18:00, for shop:

fix/tax (Codex, session 7d21e0c4), in shop-tax
  08:00 to 11:00 (3 hours), still live
  1 note, none acted on:
    at 10:06, about strong O3 a.py::charge -> b.py with feat/refunds
```

## orch digest

What happened while I was away? One summary of a day in every watched repository: the sessions, their commits, the branches merged, the overlaps found, the notes delivered and acted on, the risks still open, and the merge plan. With `orch config digest on`, the background process writes the day before's to the state folder at its first pass of each day.

```text
$ orch digest --day 2026-05-03
Digest of Sunday 3 May 2026, for shop:

shop
  1 branch merged (1 merge):
    feat/refunds (Claude Code) at 14:02 into origin/main (merge), 1 hour 31 minutes after it was ready
  1 risk still open now (1 medium):
    #2 medium O1 c.py between feat/refunds and fix/tax, since 10:10
```

## orch stats

Is it working? Each week of `orch stats` says how many branches merged, how many of those merged in the order `orch review` or `orch merge-plan` last showed, the median and 90th percentile time from ready to merged, the labels given and how many said false, the missed-note reports, and how often `orch why` and `orch trail` answered.

```text
$ orch stats
Week 1  Dec 16 to Dec 23
  ...
  merged      4 branches; 2 of the 3 placed in an order orch review or orch merge-plan showed merged in it
  to merge    median 2 h from ready to merged, 90th percentile 3 h (over 3)
  asked       orch why twice, orch trail not once
```

The orders shown and those answers' times stay in `know.json` in the state folder, and are never sent anywhere.

## Stacked work: S1 and S2

When a session builds on another's unmerged branch, Orchestraty follows the stack (`orch config stacks`, on by default). S1 (medium): the branch a session builds on moved on and changed the contract of a function the session uses; its agent hears, with what to update. S2 (weak): another session builds on this one's branch; it shows in `orch status` and interrupts nobody. See [stacks.md](stacks.md).

## In the dashboard

`orch ui` shows the same answers: a finding's view has Why, a session's view its trail, and the Review, Merge plan and Digest views list what the commands list. The views give no task line and no finding a number, and leave nothing in the state folder.

## For agents: the MCP tools

Three tools of `orch mcp` give an agent what these commands give you ([mcp-know.md](mcp-know.md)):

| Tool | What it answers |
| --- | --- |
| `why(finding?)` | The evidence behind a note this session got, as `orch why` gives it. |
| `provenance(path, line?, end?, symbol?)` | Who changed a line, some lines or a function lately, and what it caused, as `orch blame` gives it. |
| `branch_brief()` | The brief of this session's own branch, for its pull request, as `orch brief` gives it. |

Names in their answers are cleaned as notes clean them, and they carry no task line, no note's text and no label's reason.
