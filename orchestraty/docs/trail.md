# `orch trail`

What each agent did, session by session and day by day, from the record alone. `orch trail` lists the sessions of the repository you are in that were active in the last 24 hours, each told whole; `orch trail --session` tells one session's story in time order.

```bash
orch trail                       # the sessions of this repository active in the last 24 hours
orch trail --since 7d            # from a time to now: 2026-05-03T14:00, 30m, 2h, 7d
orch trail --repo ~/src/shop     # the repository (or folder project) holding that folder
orch trail --all                 # every repository the record has
orch trail --session 3f9c        # one session's story (its id, or its first characters)
orch trail --json                # the same facts as JSON
orch trail --json --with-lines   # with task lines too
```

The dashboard (`orch ui`) shows a session's story in its view, as its timeline: all of it, or the last 24 hours or the last hour. It gives no task line. Its endpoint is `GET /api/trail?session=<id>&since=<time>`, the time in UTC (ISO 8601) or in seconds since the epoch.

It reads the record and changes nothing in it; it also reads the handoffs `orch handoff` keeps in the state folder. It runs no git command (but to find the repository a folder is in), makes no network call, runs no model and uses no randomness: the same record gives the same trail. A session's worktree may be gone, and its branch deleted: what the record holds about it is still told. On a large record (70 sessions, 15,000 findings and 100,000 changes, in a repository with 20 open branches), it tells the sessions of a day in under 3 seconds, and one session's story in under a second.

## The sessions of a day

```text
Trail of the last 24 hours, since Sat 2 May 18:00, for shop:

fix/tax (Codex, session 7d21e0c4), in shop-tax
  08:00 to 11:00 (3 hours), still live
  1 note, none acted on:
    at 10:06, about strong O3 a.py::charge -> b.py with feat/refunds
  2 findings:
    strong O3 a.py::charge -> b.py with feat/refunds: found 10:05, resolved 11:30
    medium O1 c.py with feat/refunds: found 10:10, still open

origin/claude/fix-login (a cloud agent, session cloud-5be1)
  first seen 08:00, latest commit 16:20, ended 16:40: merged into the default branch
  1 commit:
    c41f0b9e27aa at 16:20, on its branch
  its branch: ready at 08:00 (first seen), merged at 16:40 into origin/HEAD (squash), 8 hours 40 minutes after it was ready

feat/refunds (Claude Code, session 3f9c2a1b), in shop-refunds
  09:00 to 12:38 (3 hours 38 minutes), ended: clear
  task: SHOP-12 "Refunds for partial orders"
  changed 2 files: a.py and c.py (added)
  2 contract changes: a.py::charge (breaking) and a.py::refund (removed)
  2 commits:
    a07c53d1e9f2 at 10:15, in its worktree
    a1e88c04b5d6 at 12:30, in its worktree
  1 note, 1 acted on:
    at 10:12, about medium O1 c.py with fix/tax, acted on
  2 findings:
    strong O3 a.py::charge -> b.py with fix/tax: found 10:05, resolved 11:30
    medium O1 c.py with fix/tax: found 10:10, still open
  1 claim:
    a.py, hard, from 10:28 until 14:00, ended 12:38 (session ended)
  1 declaration:
    a.py and c.py (charge), from 09:05 until 11:05; task: "Refunds for partial orders"
  1 handoff: 3f2a1c at 12:35
  its branch: ready at 12:31 (pushed), merged at 14:02 into origin/main (merge), 1 hour 31 minutes after it was ready
```

A session is in the trail when it worked in that time, or when something about it happened then:

- an agent's session (Claude Code, Codex, Antigravity) from its start to its last event;
- a plain-git session (changes in a worktree with no agent) while the background process followed it;
- a cloud agent's branch (`orch remote on`) from when it was first seen to its latest commit, and a teammate's (`orch team on`) from when it was first seen to their latest commit;
- any session whose branch was ready or merged in that time, or that made a commit then (a branch merged today brings in the session that ended yesterday).

Sessions come in the order they started, then by name. Each is told whole, as the record has it now, not only the part in that time:

- **Its first line:** its name (its branch; a teammate's by their name and the branch, as `orch merge-order` names it), its agent, its id (the first 8 characters, as `orch status` shows them) and its worktree's folder.
- **When:** from its start to its end, and for how long, or to its last event while it is still live; why it ended, when the record says. A cloud agent's or a teammate's branch: when it was first seen, its latest commit, and whether it is still followed.
- **Task:** its ticket, and its task line: a teammate's from their record, else the one its user confirmed with `orch team task`, else the latest one it declared with its work (the MCP tool `declare`). A task line is people's words: see below.
- **Changed:** the files it changed and the contract changes among its functions (breaking, to review, removed), as the live map last saw them; the files changed in a worktree it shared that may be another session's.
- **Commits:** each commit the record ties to it, with how: made in its worktree, in a worktree it shared (by its events, or given to each session there), or on its branch. The background process records them as sessions make them, and they stay after the worktree or the branch is gone.
- **Notes:** the notes handed to its agent, each with what it is about, and whether it was acted on by the proxy `orch stats` uses: within `acted_minutes` (30 by default) of its delivery, the session edited a file the note cites, or the finding stopped holding while it was live.
- **Findings:** the findings it was in, by when each was first found, with the other sessions in them; latent ones (that nothing uses yet) are left out, as `orch findings` leaves them out.
- **Claims, declarations and handoffs:** what it claimed (`orch claim`) and declared (`declare`), from when until when, and how each claim ended; a teammate's claims, which only inform here; the handoffs made of it (`orch handoff`).
- **Its branch:** when it was ready (pushed, its session ended, or first seen) and when its work reached the default branch, into which ref, how (`merge`, `fast-forward`, `squash`, `rebase`, `unknown`) and how long after it was ready.

Each list shows at most 10 lines, then how many more; `--json` has them all. Times are local: `HH:MM` on the day the trail is made, else with their day. With nothing in that time, the trail is one line:

```text
No session was active in shop in the last 24 hours.
```

Without `--since`, the trail covers the 24 hours before now; `--since` takes what `orch events --since` takes: an ISO 8601 time (UTC with a `Z`, else local), seconds since the epoch, or a time ago (`30s`, `10m`, `2h`, `7d`). Without `--repo` or `--all`, it covers the git repository you are in, else the folder project the record has that holds this folder. `--all` covers every repository the record has, each by its name, and leaves out those where no session was active.

## One session's story

```text
feat/refunds (Claude Code, session 3f9c2a1b), in shop-refunds, shop:
  09:00 to 12:38 (3 hours 38 minutes), ended: clear
  task: SHOP-12 "Refunds for partial orders"
  changed 2 files: a.py and c.py (added)
  2 contract changes: a.py::charge (breaking) and a.py::refund (removed)
  its branch: ready at 12:31 (pushed), merged at 14:02 into origin/main (merge), 1 hour 31 minutes after it was ready

Sunday 3 May 2026
  09:00  started
  09:05  declared a.py and c.py (charge) until 11:05; task: "Refunds for partial orders"
  09:10  edited a.py (2 edits, until 09:20)
  10:05  overlap found: strong O3 a.py::charge -> b.py with fix/tax
  10:10  overlap found: medium O1 c.py with fix/tax
  10:12  note about medium O1 c.py with fix/tax, acted on
  10:15  commit a07c53d1e9f2, in its worktree
  10:20  edited c.py
  10:28  claimed a.py (hard) until 14:00
  11:30  overlap resolved: strong O3 a.py::charge -> b.py with fix/tax
  12:30  commit a1e88c04b5d6, in its worktree
  12:31  ready (pushed) at a1e88c04b5d6
  12:35  handoff 3f2a1c
  12:38  ended: clear
  12:38  claim on a.py ended (session ended)
  14:02  merged into origin/main (merge) at a1e88c04b5d6
```

`orch trail --session ID` takes the session's id, or its first characters as `orch status` shows them. It first gives the lines that hold over the session's whole time, then each thing that happened, in time order, under the day it happened: when it started (again, if it came back) and ended, what it declared and claimed, its edits, its commits, the notes it got, the findings found and resolved, the handoffs made of it, and when its branch was ready and merged.

Edits are told by file, paths only: the edits between two other things are one line, with the files in the order they were first edited, how many edits and until when. A file outside the session's worktree keeps the path the record has. With `--since`, the story starts at that time; the first lines still tell the session whole.

## What it shows, and what it never does

It shows what the record holds: paths, functions and classes, rule ids and strengths, sessions, agents, branches, commit ids, handoff ids and times. It never shows a prompt, file contents, a diff, a commit message, a note's text, a label's reason, a command or its output, a handoff's task or test output, an author or an email.

A task line (`orch team task`, or the line an agent declared with its work) is people's words: the text shows it on a terminal, and `--json` only with `--with-lines`. Its ticket is always shown. Nothing ranks, scores or counts people: the trail is about the work, and each session is named by its branch.

## Schema 1

`orch trail --json` prints one JSON object, and its `schema` field gives the schema number. This page describes schema 1. The promise is the one [`orch status --json`](status-json.md) makes: within one schema number, fields are only added, never removed, renamed or changed in type or meaning, so a reader should ignore the fields it does not know. Times are in UTC, as `YYYY-MM-DDTHH:MM:SSZ`.

### Top level

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `as_of` | string | When the trail was made. |
| `window` | object | The time it covers, as below. |
| `everywhere` | boolean | It covers every repository the record has (`--all`). |
| `repositories` | array | The repositories it covers, as below: the one asked for, even with no session; with `--all`, those with a session, by name. |

### The window

| Field | Type | Meaning |
| --- | --- | --- |
| `start` | string | Its start. |
| `end` | string | Its end: when the trail was made. |
| `since` | boolean | `--since` gave its start; false for the last 24 hours. |

### A repository

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Its name. |
| `common_dir` | string | Its git folder (shared by all its worktrees), or a folder project's folder. |
| `sessions` | array | Its sessions active in that time, as below, in the order they started. |

### A session

| Field | Type | Meaning |
| --- | --- | --- |
| `session` | string | Its id. |
| `name` | string | As `orch merge-order` names it: its branch, a teammate's by their name and the branch. |
| `agent` | string | Its agent, such as `claude` or `codex`; `git`, `cloud` or `team` for the other kinds. |
| `kind` | string | `agent`, `plain_git`, `cloud` (a cloud agent's branch) or `team` (a teammate's branch). |
| `branch` | string | Its branch as the record has it; empty for none. |
| `worktree` | string | Its worktree; empty for a cloud agent's or a teammate's branch. |
| `live` | boolean | It is live, or its branch still followed. |
| `started` | string | When it started; when a branch was first seen. |
| `last_event` | string or null | Its last event (a plain-git session: when it was last followed); null for a branch. |
| `latest_commit` | string or null | A branch's latest commit; null for the other kinds. |
| `ended` | string or null | When it ended; null while live. |
| `ended_why` | string | Why it ended, as the record says (`orch status` shows the same); empty while live. |
| `agents` | array | A teammate's agents, as their record shares them; empty for the other kinds. |
| `ticket` | string | Its ticket; empty for none. |
| `task` | string | Its task line, empty for none. Only with `--with-lines`. |
| `files` | array | The files it changed, as below, by path. |
| `unattributed` | array | Paths changed in a worktree it shared that may be another session's. |
| `contracts` | array | Its contract changes, as below. |
| `commits` | array | Its commits, as below, oldest first. |
| `notes` | array | The notes handed to its agent, as below, in the order they were delivered. |
| `findings` | array | The findings it was in, as below, by when each was first found. |
| `claims` | array | Its claims, as below, oldest first. |
| `declarations` | array | Its declarations, as below, oldest first. |
| `handoffs` | array | The handoffs made of it, as below, oldest first. |
| `branches` | array | Its branch's readiness and merge, as below: one for each branch it worked on that was ready or merged. |

### A file

| Field | Type | Meaning |
| --- | --- | --- |
| `path` | string | Its path in the repository. |
| `status` | string | `A` added, `M` changed or `D` deleted. |

### A contract change

| Field | Type | Meaning |
| --- | --- | --- |
| `symbol` | string | The function or class, as `path::name`. |
| `kind` | string | `added`, `removed`, `moved` or `modified`. |
| `change` | string | What of it changed: `body`, `signature`, `both`, or empty. |
| `contract` | string | `breaking` or `review`; a removal whatever it says. |

### A commit

| Field | Type | Meaning |
| --- | --- | --- |
| `commit` | string | Its id. |
| `time` | string | When it was made: when it moved the worktree's HEAD, or its commit time on a branch. |
| `how` | string | How the record tied it to the session: `reflog` (made in its worktree), `events` (in a worktree it shared, the only session with events then), `shared` (in a worktree it shared, given to each session there) or `branch` (on a cloud agent's or a teammate's branch). |

### A note

| Field | Type | Meaning |
| --- | --- | --- |
| `note` | integer | Its id in the record. |
| `kind` | string | `edit`, `next`, `stop` or `wake`: the hook that carried it. |
| `delivered` | string | When it was handed to the agent. |
| `acted_on` | boolean | It counts as acted on, by the proxy above. |
| `finding` | object or null | The finding it is about: a finding's fields `key`, `rule`, `strength`, `what` and `with`, as below; null for a claim. |
| `claim` | object or null | The claim it is about, as below; null for a finding. |

### A claim a note is about

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | The key its notes are kept under: `claim\|<id>`, or `tclaim\|...` for a teammate's claim. |
| `target` | string or null | What it claims; null when the record no longer has it, or for a teammate's claim. |
| `session` | string or null | The session that made it. |
| `name` | string or null | That session, named as above. |

### A finding

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | Its key, as `orch findings --json` gives it and `orch label` takes it. |
| `rule` | string | Its rule, `O1` to `O7` or `W1`. |
| `strength` | string | `strong`, `medium` or `weak`. |
| `what` | string | It in a few words, as `orch findings` says it. |
| `with` | array | The other sessions in it, as below. |
| `role` | string | `changer` (the session made the change), `receiver` (it uses the change) or empty. |
| `first_seen` | string | When it was first found. |
| `resolved` | string or null | When it was last resolved; null when it never was. |
| `open` | boolean | It holds now. |

### Another session in it

| Field | Type | Meaning |
| --- | --- | --- |
| `session` | string | Its id. |
| `name` | string | Named as above. |

### A claim

| Field | Type | Meaning |
| --- | --- | --- |
| `claim` | integer or null | Its number, as `orch claims` gives it; null for a teammate's. |
| `kind` | string | `file`, `area` (a folder) or `symbol` (a function or class). |
| `target` | string | What it claims. |
| `file` | string | The file it is in; empty for a folder. |
| `hard` | boolean | Another session's edit there asks its user first. |
| `since` | string | When it was made. |
| `until` | string | When it would expire. |
| `ended` | string or null | When it ended before that; null when it did not. |
| `why` | string | Why it ended: `released`, `expired`, `session ended` or `session changed project`; empty when it did not. |
| `informs` | boolean | A teammate's claim, shared by their record: it only informs here. |

### A declaration

| Field | Type | Meaning |
| --- | --- | --- |
| `paths` | array | The files it named. |
| `symbols` | array | The functions and classes it named, as `path::name`. |
| `since` | string | When it was made. |
| `until` | string | When it stopped holding. |
| `task` | string | The task line given with it. Only with `--with-lines`. |

### A handoff

| Field | Type | Meaning |
| --- | --- | --- |
| `handoff` | string | Its id, as `orch handoff` printed it and `orch resume` takes it. |
| `made` | string | When it was made. |

### A branch

| Field | Type | Meaning |
| --- | --- | --- |
| `branch` | string | The branch, as `orch events` names it. |
| `ready` | object or null | When it was ready, as below; null when the record does not say. |
| `merged` | object or null | When its work reached the default branch, as below; null while it has not. |
| `seconds` | integer or null | From ready to merged; null without both. |

### Ready

| Field | Type | Meaning |
| --- | --- | --- |
| `time` | string | When. |
| `how` | string | `pushed`, `ended` (its session ended, or went on to another branch, before it was pushed), `seen` (a cloud agent's or a teammate's branch, first seen) or `merged` (merged before any of those). |
| `commit` | string | The branch's commit then. |

### Merged

| Field | Type | Meaning |
| --- | --- | --- |
| `time` | string | When the background process saw it merged. |
| `how` | string | `merge` (a merge commit), `fast-forward`, `squash`, `rebase` or `unknown` (the default branch holds its changes, edited on the way in). |
| `commit` | string | The branch's commit that was merged. |
| `into` | string | The ref of the default branch that holds it: `main` or `origin/main`, or `origin/HEAD` for a cloud agent's or a teammate's branch. |

### A story

`orch trail --session ID --json` prints one JSON object of the same schema:

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `as_of` | string | When the story was told. |
| `since` | string or null | Where the story starts (`--since`); null for its whole time. |
| `repository` | object or null | Its repository, as below; null for a session in none. |
| `session` | object | The session, as above. |
| `story` | array | What happened, as below, in time order. |

### Its repository

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Its name. |
| `common_dir` | string | Its git folder, or a folder project's folder. |

### A step

Every step has a `kind` and a `time`; the other fields depend on its kind. Steps at the same time come in this order: `started`, `declared`, `claimed`, `edits`, `commit`, `note`, `finding_opened`, `finding_resolved`, `handoff`, `ended`, `claim_ended`, `ready`, `merged`.

| Field | Type | Meaning |
| --- | --- | --- |
| `kind` | string | What happened: one of the kinds above. |
| `time` | string | When. |
| `again` | boolean | `started`: it came back after it had ended. |
| `why` | string | `ended`: why, for its last end (empty otherwise); `claim_ended`: as a claim's `why`. |
| `until` | string | `edits`: the time of the last of them; `declared`, `claimed` and `claim_ended`: as their `until`. |
| `edits` | integer | `edits`: how many. |
| `files` | array | `edits`: each file edited, as below, in the order they were first edited. |
| `commit` | string | `commit`: its id; `ready` and `merged`: as above. |
| `how` | string | `commit`: as a commit's `how`; `ready` and `merged`: as above. |
| `note` | integer | `note`: its id. |
| `note_kind` | string | `note`: as a note's `kind`. |
| `acted_on` | boolean | `note`: as above. |
| `finding` | object or null | `note`: as above; `finding_opened` and `finding_resolved`: the finding, with a finding's fields `key`, `rule`, `strength`, `what`, `with` and `role`. |
| `claim` | object, integer or null | `note`: the claim it is about, as above; `claimed` and `claim_ended`: the claim's number, as above. |
| `claim_kind` | string | `claimed` and `claim_ended`: as a claim's `kind`. |
| `target` | string | `claimed` and `claim_ended`: as above. |
| `file` | string | `claimed` and `claim_ended`: as above. |
| `hard` | boolean | `claimed` and `claim_ended`: as above. |
| `informs` | boolean | `claimed` and `claim_ended`: as above. |
| `paths` | array | `declared`: as above. |
| `symbols` | array | `declared`: as above. |
| `task` | string | `declared`: as above, only with `--with-lines`. |
| `handoff` | string | `handoff`: its id. |
| `branch` | string | `ready` and `merged`: the branch. |
| `into` | string | `merged`: as above. |

### A file edited

| Field | Type | Meaning |
| --- | --- | --- |
| `path` | string | Its path in the session's worktree, or the path the record has when it is outside. |
| `edits` | integer | How many times it was edited then. |
