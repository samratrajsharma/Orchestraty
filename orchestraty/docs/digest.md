# `orch digest`

One short summary instead of many pings. `orch digest` says what happened between the sessions in the last 24 hours, in every repository you watch, and which risks are still open.

```bash
orch digest                      # the last 24 hours, in every watched repository
orch digest --day 2026-05-03     # one day, from midnight to midnight in local time
orch digest --since 7d           # from a time to now: 2026-05-03T14:00, 30m, 2h, 7d
orch digest --repo ~/src/shop    # only the repository (or folder project) holding that folder
orch digest --json               # the same facts as JSON
orch digest --markdown           # as the daily file has it
```

The dashboard (`orch ui`) shows the digest of today, or of one of the seven days before, in its Digest view, in the same words; a day on which nothing happened says so. Its open risks have no numbers there (`orch digest` gives them in a terminal). Its endpoint is `GET /api/digest?day=YYYY-MM-DD`.

It reads the record and changes nothing in it. It runs git only to read the open branches for the merge plan, as [`orch merge-plan`](merge-plan.md) does, and to find the repository `--repo` names. It makes no network call, runs no model, and uses no randomness: the same record and git give the same digest. On a large record (70 sessions, 15,000 findings and 100,000 changes, in a repository with 20 open branches), it makes the digest of a day in under 3 seconds.

## What it says

```text
Digest of Sunday 3 May 2026, for shop:

shop
  4 sessions worked:
    fix/tax (Codex), 00:15 to 11:00 (10 hours 45 minutes), still live
    feat/refunds (Claude Code), 09:00 to 12:38 (3 hours 38 minutes), ended
    chore/docs (plain git), 14:00 to 15:30 (1 hour 30 minutes), still live
    asha's search (team sync), latest commit at 17:05
  2 commits by 1 session:
    feat/refunds (Claude Code): 2 commits, 10:15 to 12:30
  1 branch merged (1 merge):
    feat/refunds (Claude Code) at 14:02 into origin/main (merge), 1 hour 31 minutes after it was ready
  2 overlaps found (1 strong, 1 medium), 1 resolved:
    strong O3 a.py::charge -> b.py between feat/refunds and fix/tax: found 10:05, resolved 11:30
    medium O1 c.py between feat/refunds and fix/tax: found 10:10
  2 notes delivered, 1 acted on:
    to fix/tax (Codex) at 10:06, about strong O3 a.py::charge -> b.py between feat/refunds and fix/tax, acted on
    to feat/refunds (Claude Code) at 10:12, about medium O1 c.py between feat/refunds and fix/tax
  1 risk still open now (1 medium):
    #2 medium O1 c.py between feat/refunds and fix/tax, since 10:10
  merge plan for 2 open branches:
    1. feat/refunds
    2. fix/tax
  1 label given (1 harmless):
    harmless: strong O3 a.py::charge -> b.py between feat/refunds and fix/tax, at 12:05
  1 missed-note report:
    about fix/tax at 13:30

Nothing happened in tools.

The numbers are those orch findings gives; they hold for 24 hours, and orch label <number> takes them.
```

Each repository with something to say gets a block, its sections in this order, each one line and then a line for each thing it counts (at most 10; `--json` has them all). A section with nothing to say is left out, and so is a repository where nothing happened and nothing is open: they are named together in one line at the end. When nothing happened anywhere and nothing is open, the digest is one line:

```text
Nothing happened on Sunday 3 May 2026 in the 2 watched repositories.
```

- **Sessions worked:** each session with its branch (a teammate's branch as `orch status` names it), its agent and for how long. An agent's session (Claude Code, Codex, Antigravity) counts from its first to its last event in that time. A plain-git session (changes in a worktree with no agent) counts while it was followed then. A cloud agent's branch (`orch remote on`) and a teammate's (`orch team on`) count by their latest commit, when that commit is in that time. "Ended" means the session ended in that time; "still live", that it is live now.
- **Commits by session:** the commits made in that time, by their time, under the session that made them, with how many and when. They are the commits the record ties to a session (as `orch trail` lists them): those made in its worktree here, and those on a cloud agent's or a teammate's branch.
- **Branches merged:** the sessions' branches whose work reached the default branch in that time, as `orch events` logs them (`branch_merged`): into which ref of the default branch, how (`merge` for a merge commit, `fast-forward`, `squash`, `rebase`, or `other` when the default branch holds its changes but they were edited on the way in), and how long after the branch was ready (pushed, its session ended, or first seen).
- **Overlaps found and resolved:** the findings of the overlap rules (`orch findings`) found in that time, by strength, and those resolved in it, even if found before; one resolved and then found again says when. A finding that nothing uses yet (latent) is left out, as `orch findings` leaves it out.
- **Notes delivered and acted on:** the notes handed to their agent in that time, each with what it is about: a finding, a claim (`orch claim`) or a teammate's claim. A note counts as acted on by the proxy `orch stats` uses: within `acted_minutes` (30 by default) of its delivery, the receiving session edited a file the note cites, or the finding stopped holding while that session was live. A note its agent had already heard through another copy is not counted.
- **Risks still open:** the open strong and medium findings when the digest is made (`as_of`), strong first and then the latest seen. Each has the short number `orch findings` gives, which `orch label` takes for 24 hours. A number given earlier stays; a new one comes after the highest still held. For a day long past, the line says "still open now".
- **Merge plan:** when two or more branches are open, one line for each, in the order [`orch merge-plan`](merge-plan.md) gives: a parent before its children, a branch that changes something before those that use it, and branches that each use what the other changes together in one step. It is the plan when the digest is made, like the risks; for a day long past too. `orch merge-plan` gives each step in full.
- **Labels given:** the labels given in that time (`orch label`), each finding's latest, by verdict.
- **Missed-note reports:** the reports made in that time (`orch missed`), with the session each names. A report that names no session is counted at the end, when every repository is shown.

Times are local, as `HH:MM` in a digest of one day (24:00 is its end), else with their day. Counts take their plural ("1 session", "2 sessions"). Nothing ranks, scores or counts people: the digest is about the work, and a session is named by its branch.

## The day, and other windows

Without `--day` or `--since`, a digest covers the 24 hours before now. `--day YYYY-MM-DD` covers that local day, from midnight to midnight (23 or 25 hours on the day clocks change); a day after today is refused. `--since` takes what `orch events --since` takes: an ISO 8601 time (UTC with a `Z`, else local), seconds since the epoch, or a time ago (`30s`, `10m`, `2h`, `7d`). `--day` and `--since` go one at a time.

Without `--repo`, a digest covers every watched repository: those you `orch watch`, and with `orch init`'s "follow every project" (`watch_all`) every project the record has that you did not `orch unwatch`. `--repo DIR` covers the git repository holding `DIR`, else the folder project the record has that holds it, watched or not.

## The daily file

```bash
orch config digest on    # write the day before's digest each day
orch config digest off   # stop; the files written stay
orch config              # lists it beside steer, wake and track
```

While it is on, the background process writes the digest of the day before to `digests/YYYY-MM-DD.md` in the state folder at its first pass of each local day, in the Markdown form `orch digest --day YYYY-MM-DD --markdown` prints. It keeps the last 30 such files and removes older ones; it leaves every other file in that folder alone. It is off by default.

A day's file is written once: a later pass, or a coordinator started later that day, leaves it as it is. The background process stops when no session has been active for a while, and a hook starts it again with the next event: the file is then written at that first pass, or the first after `orch config digest on`. A day passed with no pass at all is not written later; `orch digest --day` shows it at any time. The numbers in a file are those given when it was written, and hold for 24 hours from then.

`orch doctor` says when the daily digest is on, where the files are and which is the latest.

## What it shows, and what it never does

It shows what the record holds: paths, functions and classes, rule ids and strengths, sessions, agents, branches, commit ids, short numbers, counts and times. It never shows a note's text, a label's reason, the words of a missed-note report, a task line (`orch team task`), a prompt, file contents, a diff, a commit message, a command or its output, an author or an email.

It writes nothing to the record. To give its short numbers, it keeps them where `orch findings` keeps them (`finding-numbers.json` in the state folder), so `orch label` takes them. The daily file is the only other file it writes, and only while it is on: see [SECURITY.md](../../SECURITY.md).

## Schema 1

`orch digest --json` prints one JSON object, and its `schema` field gives the schema number. This page describes schema 1. The promise is the one [`orch status --json`](status-json.md) makes: within one schema number, fields are only added, never removed, renamed or changed in type or meaning, so a reader should ignore the fields it does not know. Times are in UTC, as `YYYY-MM-DDTHH:MM:SSZ`.

### Top level

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `as_of` | string | When the digest was made: the risks are those open then. |
| `window` | object | The time it covers, as below. |
| `repositories` | array | The repositories it covers, as below: those you `orch watch` first, then the others the record has. |
| `missed_without_session` | integer or null | The missed-note reports in that time that name no session the record has; null with `--repo`. |

### The window

| Field | Type | Meaning |
| --- | --- | --- |
| `start` | string | Its start. |
| `end` | string | Its end, not included. |
| `day` | string or null | The local day, as `YYYY-MM-DD`, for `--day` and the daily file; null otherwise. |

### A repository

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Its name. |
| `common_dir` | string | Its git folder (shared by all its worktrees), or a folder project's folder. |
| `quiet` | boolean | Nothing happened in it in that time (risks may still be open). |
| `sections` | object | Each section by its name, in order: `sessions`, `commits`, `merged`, `overlaps`, `notes`, `risks`, `merge_plan`, `labels`, `missed`, as below. Each is there even when it is empty. |

### The sessions section

| Field | Type | Meaning |
| --- | --- | --- |
| `count` | integer | The sessions that worked. |
| `items` | array | Each one, as below, in the order they started (a branch counted by its commit, at that commit). |

### A session

| Field | Type | Meaning |
| --- | --- | --- |
| `session` | string | Its id. |
| `kind` | string | `agent`, `plain_git`, `cloud` (a cloud agent's branch) or `team` (a teammate's branch). |
| `agent` | string | Its agent, such as `claude` or `codex`; `git`, `cloud` or `team` for the other kinds. |
| `name` | string | As `orch merge-order` names it: its branch, a teammate's by their name and the branch. |
| `branch` | string | Its branch as the record has it. |
| `start` | string or null | Its first event in that time, or when a plain-git session was first followed in it; null for a branch counted by its commit. |
| `end` | string | Its last event in that time, or its latest commit. |
| `seconds` | integer or null | From `start` to `end`; null with no `start`. |
| `live` | boolean | It is live when the digest is made. |

### The commits section

| Field | Type | Meaning |
| --- | --- | --- |
| `count` | integer | The commits the repository's sessions made in that time. |
| `sessions` | integer | The sessions that made them. |
| `items` | array | Each session's, as below, in the order of their first commit in that time. |

### A session's commits

| Field | Type | Meaning |
| --- | --- | --- |
| `session` | string | Its id. |
| `name` | string | Named as above. |
| `agent` | string | Its agent, as above. |
| `branch` | string | Its branch as the record has it. |
| `count` | integer | Its commits in that time. |
| `commits` | array | Each one, as below, oldest first. |

### A commit

| Field | Type | Meaning |
| --- | --- | --- |
| `commit` | string | Its id. |
| `time` | string | When it was made: when it moved the worktree's HEAD, or its commit time on a branch. |
| `how` | string | How the record tied it to the session: `reflog` (made in its worktree), `events` (in a worktree it shared, the only session with events then), `shared` (in a worktree it shared, given to each session there) or `branch` (on a cloud agent's or a teammate's branch). |

### The merged section

| Field | Type | Meaning |
| --- | --- | --- |
| `count` | integer | The sessions' branches merged in that time. |
| `by_how` | object | `merge`, `fast-forward`, `squash`, `rebase` and `unknown`: how many were merged each way. |
| `items` | array | Each one, as below, in the order they were merged. |

### A branch merged

| Field | Type | Meaning |
| --- | --- | --- |
| `session` | string | The session whose branch it is. |
| `name` | string | That session, named as above; the branch itself when the session has moved to another. |
| `agent` | string | Its agent, as above. |
| `branch` | string | The branch. |
| `how` | string | `merge` (a merge commit), `fast-forward`, `squash`, `rebase` or `unknown` (the default branch holds its changes, edited on the way in). |
| `into` | string | The ref of the default branch that holds it: `main` or `origin/main`, or `origin/HEAD` for a cloud agent's or a teammate's branch. |
| `commit` | string | The branch's commit that was merged. |
| `at` | string | When the background process saw it merged. |
| `ready` | string or null | When the branch was ready (pushed, its session ended, or first seen; when it was merged, for one merged before); null when the record does not say. |
| `seconds` | integer or null | From `ready` to `at`; null with no `ready`. |

### The overlaps section

| Field | Type | Meaning |
| --- | --- | --- |
| `found` | integer | The findings found in that time, for the first time or again after they were resolved in it (latent ones left out). |
| `resolved` | integer | The findings resolved in that time. |
| `by_strength` | object | `strong`, `medium` and `weak`: how many of those found had each. |
| `items` | array | Each finding found or resolved, as below, in the order of the first of those times. |

### An overlap

A finding's fields (below), and:

| Field | Type | Meaning |
| --- | --- | --- |
| `found` | string or null | When it was found in that time; null when it was found before (and resolved in that time). |
| `resolved` | string or null | When it was last resolved in that time; null when it was not. |
| `found_again` | string or null | When it was found again after it was last resolved, in that time; null when it was not. |
| `open` | boolean | It is open when the digest is made. |

### The notes section

| Field | Type | Meaning |
| --- | --- | --- |
| `delivered` | integer | The notes handed to their agent in that time. |
| `acted_on` | integer | How many of them count as acted on (the proxy above). |
| `acted_minutes` | integer | The proxy's window, in minutes (`acted_minutes` in the settings). |
| `items` | array | Each note, as below, in the order they were delivered. |

### A note

| Field | Type | Meaning |
| --- | --- | --- |
| `note` | integer | Its id in the record. |
| `kind` | string | `edit`, `next`, `stop` or `wake`: the hook that carried it. |
| `session` | string | The session it was delivered to. |
| `name` | string | That session, named as above. |
| `delivered` | string | When. |
| `acted_on` | boolean | It counts as acted on. |
| `finding` | object or null | The finding it is about, as below; null for a claim. |
| `claim` | object or null | The claim it is about, as below; null for a finding. |

### A claim

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | The key its notes are kept under: `claim\|<id>`, or `tclaim\|...` for a teammate's claim. |
| `target` | string or null | What it claims: a file, a folder or a function; null for a teammate's claim. |
| `session` | string or null | The session that made it; null for a teammate's claim. |
| `name` | string or null | That session, named as above. |

### The risks section

| Field | Type | Meaning |
| --- | --- | --- |
| `count` | integer | The open strong and medium findings when the digest is made (latent ones left out). |
| `by_strength` | object | `strong` and `medium`: how many have each. |
| `items` | array | Each one, as below: strong first, then the latest seen. |

### A risk

A finding's fields (below), and:

| Field | Type | Meaning |
| --- | --- | --- |
| `number` | integer or null | Its short number, which `orch label` takes for 24 hours; null when the state folder cannot keep it. |
| `first_seen` | string | When it was first found. |
| `last_seen` | string | When it last held. |

### The merge plan section

| Field | Type | Meaning |
| --- | --- | --- |
| `branches` | integer | The open branches when the digest is made; 0 when fewer than two are open, or they cannot be read. |
| `items` | array | Each open branch, as below, in the order to merge them. |

### A branch in the plan

| Field | Type | Meaning |
| --- | --- | --- |
| `step` | integer | Its step in the plan, from 1; branches merged together share one. |
| `key` | string | Its key, as `orch merge-plan --json` gives it: `local:<branch>`, or a cloud agent's or a teammate's session id. |
| `name` | string | Its name, as `orch merge-order` names it. |
| `kind` | string | `local`, `cloud` or `team`. |
| `together_with` | array | The names of the branches in the same step: merge them together, or agree first. |

### The labels section

| Field | Type | Meaning |
| --- | --- | --- |
| `count` | integer | The findings labelled in that time. |
| `by_verdict` | object | `real`, `harmless` and `false`: how many have each, by their latest label in that time. |
| `items` | array | Each one, as below, in the order of their latest label. |

### A label

A finding's fields (below), and:

| Field | Type | Meaning |
| --- | --- | --- |
| `verdict` | string | `real`, `harmless` or `false`: the latest in that time. |
| `at` | string | When it was given. Its reason is never shown. |

### The missed section

| Field | Type | Meaning |
| --- | --- | --- |
| `count` | integer | The missed-note reports in that time about a session of this repository. |
| `items` | array | Each one, as below, oldest first. |

### A report

| Field | Type | Meaning |
| --- | --- | --- |
| `at` | string | When it was made. Its words are never shown. |
| `session` | string | The session it names. |
| `name` | string | That session, named as above. |

### A finding

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | Its key, as `orch findings --json` gives it and `orch label` takes it. |
| `rule` | string | Its rule, `O1` to `O7`, `W1`, `S1` or `S2`. |
| `strength` | string | `strong`, `medium` or `weak`. |
| `symbol` | string | The function or class it is about, as `path::name`; empty for none. |
| `file` | string | The file it is about; empty for none. |
| `what` | string | It in a few words, as `orch findings` says it. |
| `sessions` | array | The sessions it is between, as below. |

### A session it is between

| Field | Type | Meaning |
| --- | --- | --- |
| `session` | string | Its id. |
| `name` | string | Named as above. |
