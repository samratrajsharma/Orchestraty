# orch brief

A short summary of one branch, with its sources, for you to paste into the description of its pull request. It prints; it never posts anything anywhere.

```bash
orch brief                    # the branch checked out here
orch brief feat/refunds       # a branch by name
orch brief origin/feat/x      # a teammate's or a cloud agent's branch, as orch status names it
orch brief --json             # the same, as JSON
orch brief --with-lines       # a teammate's task line too
```

`--repo DIR` names a folder inside another repository. The record must know the repository: it does once an agent works in it while it is watched.

## What it says

In Markdown, under 40 lines whatever the branch:

```markdown
## Brief of `feat/refunds`
In `shop`: 2 commits from its base `19f6fa47` to its tip `4a93d5e0`, 2 files, +3 -1 lines; from the record and git at 2026-12-26 16:58 UTC.
In the merge plan: step 1 of 3, first; then update `fix/tax` before it merges.

### Made by
- session `3f9c2a1b`, Claude Code here, live: 1 commit, `a72d2a33`; ticket `PAY-12`; task `refunds in euros`
- session `7d21e0c4`, Codex here: 1 commit, `4a93d5e0`

### Changes
- `a.py` modified (`a72d2a33`): `charge` breaking change (parameter currency removed), 1 caller
- `c.py` added (`4a93d5e0`): `helper` added

### Overlaps with other open branches
- #4 strong O3, `a.py::charge -> b.py` with `fix/tax` (session `aa11bb22`): still open; 1 note delivered, not acted on
- #2 medium O2, `a.py::charge` with `feat/fees` (session `c0ffee12`): resolved 2026-12-26 15:40 UTC; 1 note delivered, acted on; labelled real

### Still open
- #4 strong O3, `a.py::charge -> b.py` with `fix/tax` (session `aa11bb22`): `orch why 4`
```

- **The first lines:** the repository, the branch's base and tip, how many commits, files and lines, and when it was read. A branch built on another open branch says so, and its own work starts after the newest commit it shares with that one. Then its place in the merge plan, as [orch merge-plan](merge-plan.md) orders the open branches: its step, the branches to merge before it, those to merge with it (or agree with first), and those to update before they merge after it. A branch no session worked on is not in the plan, and says nothing of it.
- **Made by:** each session that made some of the branch's commits, with its agent, whether it is live, and its commits. A commit is a session's when the record has that commit for it; when the session made a commit with the same change (a rebase or a cherry-pick: "a copy"); or when the commit is the change of the session's whole range (a squash merge: "a squash"). Your own sessions show the ticket and the task line you confirmed with `orch team task`. A teammate's branch shows its ticket, and its task line only with `--with-lines`. Commits no session made are named too. When none of the branch's commits is a session's, the line says "no session Orchestraty saw made this branch".
- **Changes:** each file that differs from the base to the tip, with the commits that changed it, and the functions and classes in it whose code changed. Each one says whether it was added, removed or moved, or how its contract changed, as the live map rates a session's change: a breaking change (with its first reason), a change to review, a compatible change, or its body only. It also says how many places in the repository at the base call it or inherit from it. Static calls inside functions only; calls at module level and dynamic calls are not counted.
- **Overlaps with other open branches:** each finding between the branch's sessions and those of another open branch ([orch review](review.md) lists them), with how it was settled. It says whether the finding was resolved and when, how many of its notes were delivered and how many were acted on (by the measure `orch stats` uses), and the latest label given.
- **Still open:** every open finding of the branch's sessions, with the number `orch why` and `orch label` take for 24 hours.

Every line names its source: a finding number, a short commit id or a session id. A list longer than six shows six and says how many more, as notes cut theirs; `--json` has them all. Latent findings (nothing uses the change yet) are left out, as `orch findings` leaves them out.

Names from git and the record (paths, functions, branches, task lines) are printed as code spans, so nothing in them is read as a link, a mention or emphasis.

## What it reads

The branch's base is where it leaves the default branch or, for a branch built on another open branch, the newest commit it shares with that one, as `orch review` takes it. Its commits and changes run from the base to the tip: what the pull request holds, never a session's uncommitted work. A branch no session worked on is briefed from git alone.

It reads the record and git and changes neither. git runs in a scratch repository in the state folder, which reads the repository's objects and those of the shadow repository, and is removed when the brief is made. The numbers it gives are kept where `orch findings` keeps them. On a large record (70 sessions, 15,000 findings and 100,000 changes, in a repository with 20 open branches), it briefs a branch in under 2 seconds, once the code graph of the default branch is built, as for `orch review`. On Windows, where a process takes longer to start, the 70 or so git commands it runs can add a second or more.

It shows paths, symbols, contracts, rule ids, sessions, agents, branches, commit ids, times and counts, and the task lines above. It never shows a commit message, a diff, a note's text or a label's reason.

It refuses:
- in a folder outside a repository the record has;
- with a detached HEAD and no branch named;
- for the default branch;
- for a branch that is not there, or whose tip cannot be read.

For a branch that holds no work not yet on the default branch, merged ones included, it prints one line saying there is nothing to brief.

## JSON

`orch brief --json` prints one object. Its `schema` field gives the schema number; this page describes schema 1. Within one schema number, fields are only added, never removed, renamed or changed in type or meaning. Times are in UTC, as `YYYY-MM-DDTHH:MM:SSZ`.

### The object

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `as_of` | string (time) | When it was read. |
| `repository` | object | `name` and `common_dir`: the repository and its git folder. |
| `default` | string | The default branch's name, as the repository knows it (`origin/main`, `main`); `""` when it has none. |
| `branch` | object | The branch, as below. |
| `made_by` | array | The sessions that made some of its commits, as below, in the order of their first commit. |
| `unmatched` | array of strings | Its commits no session made, oldest first. |
| `files` | array | The files that differ from its base to its tip, as below. |
| `overlaps` | array | Its overlaps with the other open branches, as below: the strongest first, then the open ones, then the latest. |
| `open` | array | The open findings of its sessions, as below: the strongest first, then the latest. |
| `plan` | object or null | Its place in the merge plan, as below; null for a branch the plan does not hold (one no session worked on) and for one with nothing to brief. |
| `unread` | array of strings | What could not be read, such as `its callers: the code at its base cannot be indexed`. |

### The branch

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | `local:<branch>` for a branch here, the session id for a cloud agent's or a teammate's, as `orch review` keys it. |
| `kind` | string | `local`, `cloud` or `team`. |
| `name` | string | Its name as merge order names it. |
| `branch` | string | Its name as the record or git has it. |
| `open` | boolean | Whether it holds work that is not on the default branch yet; `false`: there is nothing to brief, and the lists are empty. |
| `tip` | string | Its tip commit. |
| `base` | string | The commit its work starts from; `""` when it shares none with the default branch. |
| `parent` | object or null | The open branch it is built on: `key` and `name`. |
| `commits` | integer | How many commits run from its base to its tip (at most the newest 1000 are read). |
| `size` | object | `files`, `added` and `removed`: files and lines from its base to its tip. |

### A session that made it

| Field | Type | Meaning |
| --- | --- | --- |
| `session` | string | The session's id. |
| `name` | string | The session as merge order names it: its branch, a teammate's by person and branch. |
| `agent` | string | Its agent as the record has it: `claude`, `codex`, `antigravity`, `git`, `cloud` or `team`. |
| `kind` | string | `agent` for a session with hooks, else `git`, `cloud` or `team`. |
| `branch` | string | The branch it worked on, which can be another than the one briefed when a copy of its commit is on this one. |
| `live` | boolean | Whether it is live. |
| `agents` | array of strings | The agents behind it: its own, or those a teammate's record names. |
| `commits` | array | The branch's commits it made, as below, oldest first. |
| `ticket` | string | Its ticket (`PAY-12`, `#12`); `""` for none. |
| `line` | string | Its task line, as `orch team task` set it: always for your own sessions, and for a teammate's branch only with `--with-lines` (without it, the field is not there). |

### A commit it made

| Field | Type | Meaning |
| --- | --- | --- |
| `commit` | string | The commit on this branch. |
| `matched` | string | How it is the session's: `commit` (the session made it), `patch` (the session made a commit with the same change: a rebased or cherry-picked copy) or `range` (it is the change of the session's whole range: a squash). |
| `shared` | boolean | The session shared its worktree with others when the commit was made, and each of them is given it. |

### A file

| Field | Type | Meaning |
| --- | --- | --- |
| `path` | string | Its path in the repository. |
| `status` | string | `A` (added), `M` (modified) or `D` (deleted). |
| `commits` | array of strings | The branch's commits that changed it, oldest first. |
| `symbols` | array | Its functions and classes whose code changed, as below. |

### A function or class

| Field | Type | Meaning |
| --- | --- | --- |
| `symbol` | string | It, as `path::name`; for a move, where it is now. |
| `kind` | string | `added`, `removed`, `moved` or `modified`. |
| `contract` | string | Whether the change keeps its callers working, as the engine judged it: `breaking`, `review`, `compatible` or `none`. |
| `reasons` | array of strings | The reasons the engine gave. |
| `file` | string | Its file. |
| `moved_from` | string | Where it was, for a move, as `path::name`; else `""`. |
| `type` | string | `function`, `method` or `class`; `""` when the engine has none for it. |
| `callers` | integer or null | The places in the repository at the base that call it or inherit from it; null when the code at the base cannot be indexed. |

### An overlap

| Field | Type | Meaning |
| --- | --- | --- |
| `number` | integer or null | Its number, as `orch findings` gives it, which `orch why` and `orch label` take for 24 hours; null when the state folder cannot keep it. |
| `key` | string | The finding's key. |
| `rule` | string | Its rule (`O1` to `O7`, `W1`). |
| `strength` | string | `strong`, `medium` or `weak`. |
| `what` | string | It in a few words, as `orch findings` says it. |
| `with` | array | The other open branches it is with, as below. |
| `state` | string | `open` or `resolved`. |
| `first_seen` | string (time) | When it was first seen. |
| `resolved` | string (time) or null | When it was resolved. |
| `notes` | object | Its notes, as below. |
| `label` | string | The latest verdict given to it (`real`, `harmless`, `false`); `""` for none. Never the reason. |

### Another open branch

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | Its key, as `orch review` keys it. |
| `name` | string | Its name as merge order names it. |
| `sessions` | array of strings | Its sessions the finding is with. |

### Its notes

| Field | Type | Meaning |
| --- | --- | --- |
| `delivered` | integer | How many of its notes were handed to their agent. |
| `acted_on` | integer | How many of those were acted on: within `acted_minutes` of its delivery (30 by default), the receiving session edited a file the note cites, or the finding stopped holding while that session was live. |

### An open finding

| Field | Type | Meaning |
| --- | --- | --- |
| `number` | integer or null | Its number, as above. |
| `key` | string | The finding's key. |
| `rule` | string | Its rule. |
| `strength` | string | `strong`, `medium` or `weak`. |
| `what` | string | It in a few words. |
| `with` | array | The other open branches it is with, as above; empty for one with no other open branch. |

### Its place in the merge plan

| Field | Type | Meaning |
| --- | --- | --- |
| `step` | integer | Its step, as `orch merge-plan` numbers them. |
| `steps` | integer | How many steps the plan has. |
| `after` | array | The branches of the steps before it, in the order to merge them, as below. |
| `together` | array | The other branches of its own step, to merge with it or agree with first, as below. |
| `update` | array | The later branches to update before they merge, once it is merged (they use what it changes, or are built on it), as below. |

### A branch in the plan

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | Its key, as `orch review` keys it. |
| `name` | string | Its name as merge order names it. |
