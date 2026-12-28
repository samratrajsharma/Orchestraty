# `orch blame`

From any line, or any change to a function's contract, back to the session, the agent and the task that made it.

```bash
orch blame src/pay.py              # every line of the file
orch blame src/pay.py:120          # one line
orch blame src/pay.py:120-160      # a range of lines
orch blame src/pay.py::charge      # the history of charge's contract on this branch
orch blame src/pay.py::Cart.total  # a method, named as orch findings names it
orch blame src/pay.py --limit 20   # at most 20 line ranges, or contract changes
orch blame src/pay.py --json       # the same facts as JSON
```

It reads the record and git, and changes neither. It runs only local git commands, and the repository's own filter programs and hooks do not run for it. It makes no network call, runs no model and uses no randomness: the same record and git give the same answer. On a large record (70 sessions, 15,000 findings and 100,000 changes, in a repository with 20 open branches), it blames a file whose 51 commits 50 sessions made in under a second.

## Lines

```text
src/pay.py, lines 1-40, on feat/refunds:
  1-12   4cf2ae56dfbc
  13-30  a8fccfa21288
  31-38  5be1c0d2e3f4
  39-40  not committed yet

4cf2ae56dfbc (Tue 22 Dec 2026 09:00): not made in a session Orchestraty saw
a8fccfa21288 (Wed 23 Dec 2026 10:15): feat/refunds (Claude Code, session 3f9c2a1b), made in its worktree
    task: SHOP-12 "Refunds for partial orders"
5be1c0d2e3f4 (Wed 23 Dec 2026 11:40): fix/tax (Codex, session 7d21e0c4), cherry-picked from its commit 0e1d2c3b4a59
```

`orch blame` runs `git blame` on the lines asked for, as the working copy has them (as the current commit has them when the file is gone from the working copy), and groups the lines by the commit that last changed them. Then, for each commit, it says which session made it, from what the record keeps of the commits sessions make:

- **made in its worktree:** the session made this very commit. In a worktree two sessions shared, the commit goes to the one with events around its time, or to each when several had; a cloud agent's or a teammate's commit was made on its branch. Where the repository's team policy says `share.commits: pushed`, a teammate's record names the commits each of their sessions made: such a commit is **made as its teammate's record says**, by their session, with the agent their record gives, even once their branch is merged or gone (see [team commits](team-commits.md)).
- **rebased:** the session made a commit with the same change (the same patch id), and this copy is on the session's branch now, or its branch was merged by a rebase (as [`orch events`](events-json.md) logs it).
- **cherry-picked:** such a copy anywhere else.
- **part of a squash merge of its branch:** the commit's change is all of the session's work on its branch, from its base to its last commit.

Each session comes with its name (its branch; a teammate's by their name and the branch, as `orch merge-order` names it), its agent, its id (the first 8 characters), and its task line if it has one: a teammate's from their record, else the one its user confirmed with `orch team task`, else the latest one it declared with its work. A commit no session made says **not made in a session Orchestraty saw**. Lines changed in the working copy since the last commit say **not committed yet**. A file no commit of this branch has (a new file) says so, and nothing more.

Line numbers count from 1; `path:N` asks for one line and `path:N-M` for a range, which ends at the file's last line; one that starts past it is refused. `--limit N` shows the first N ranges.

## A function's contract

```text
src/pay.py::bill, on main: its contract, newest first (it is not there now):
  8b554a639c91  Thu 24 Dec 2026 16:20  removed (breaking)
      feat/cleanup (Claude Code, session 3f9c2a1b), made in its worktree
      caused: strong O4 src/pay.py::bill -> src/cart.py (removed), still open
  69daa052db6e  Thu 24 Dec 2026 11:05  moved from src/calc.py::bill to src/pay.py::bill (review)
      fix/tax (Codex, session 7d21e0c4), made in its worktree
  d7d4790b1f87  Wed 23 Dec 2026 17:30  renamed from src/calc.py::charge to src/calc.py::bill (breaking)
      not made in a session Orchestraty saw
  b316fd7131a0  Wed 23 Dec 2026 12:02  signature changed (compatible: new optional parameter rate)
      fix/tax (Codex, session 7d21e0c4), made in its worktree
      caused: medium O3 src/calc.py::charge -> src/cart.py, still open
  8d8eb37fe924  Wed 23 Dec 2026 10:15  signature changed (breaking: new required parameter currency)
      feat/refunds (Claude Code, session 3f9c2a1b), made in its worktree
      caused: strong O3 src/calc.py::charge -> src/cart.py, resolved
  8e380cfa85f8  Tue 22 Dec 2026 09:00  added
      feat/refunds (Claude Code, session 3f9c2a1b), made in its worktree
```

Name a Python function, method or class as `orch findings` names it: `path::name` or `path::Class.method`, the path from the repository's top. `orch blame` tells the history of its contract on the current branch, newest first, back to the commit that added it:

- **signature changed:** its parameters, their kinds, defaults or annotations, its return annotation, its decorators, or whether it is async, with the verdict the live map gives a session's change (`breaking`, `review`, `compatible` or `none`) and the reasons, made of parameter names. A change of its body alone is not a change of its contract and is left out.
- **renamed:** to another name in the same commit, with the same body. Git and the engine see a rename as one function removed and another added; it counts as a rename here when the two have the same body and kind and are the only such pair in the commit. A rename that keeps the old name bound to the new one (`charge = bill`) is one too.
- **moved:** to another file, with the same name and body, as the live map finds moves.
- **removed:** gone, with nothing that takes its place.
- **added:** the commit it first appeared in, where the history ends.

It follows the function back through its renames and moves, so the history of a function that is not there any more (`(it is not there now)`) starts where it went. The parses of each version of a file are kept by its blob id for the run, so a commit's two sides are each read once; at most 500 commits of a function's files are read, and the last line says when the history was cut there or by `--limit`. Merge commits are left out: the commits of the branches they merge are in. A version of a file that does not parse (a commit of an edit half done) says nothing, so a change made across it can be missed.

Each change comes with the sessions that made its commit, as above, and the findings it caused: the findings in the record about that function whose changer is one of those sessions, each with the oldest such change (the record does not say which commit caused a finding; adding a function causes none).

## What it shows, and what it never does

It shows commit ids and times, paths, functions, line numbers, sessions, agents, branches, rule ids and contract verdicts. It never shows an author or an email (plain `git blame` shows them to anyone who wants them), a line's content, a diff, a commit message, a prompt, a note's text, a command or its output.

A task line (`orch team task`, or the line an agent declared with its work) is people's words: the text shows it on a terminal, and `--json` only with `--with-lines`. Its ticket is always shown. Nothing ranks, scores or counts people.

## Schema 1

`orch blame --json` prints one JSON object, and its `schema` field gives the schema number. This page describes schema 1. The promise is the one [`orch status --json`](status-json.md) makes: within one schema number, fields are only added, never removed, renamed or changed in type or meaning, so a reader should ignore the fields it does not know. Times are in UTC, as `YYYY-MM-DDTHH:MM:SSZ`.

### The lines of a file

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `as_of` | string | When it was asked. |
| `of` | string | `lines` |
| `repository` | object | The repository, as below. |
| `path` | string | The file, from the repository's top. |
| `lines` | object | The lines asked for, as below. |
| `history` | boolean | A commit of this branch has the file; false for a new file. |
| `ranges` | array | Its lines grouped by commit, as below, in order. |
| `commits` | array | The commits those ranges name, as below, in the order they first appear. |
| `limited` | boolean | `--limit` left ranges out. |

### The repository

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Its name. |
| `common_dir` | string | Its git folder, shared by all its worktrees. |
| `worktree` | string | The worktree it was read in. |
| `branch` | string | That worktree's branch; empty for a detached HEAD. |
| `head` | string | Its current commit; empty on a branch with no commit yet. |

### The lines asked for

| Field | Type | Meaning |
| --- | --- | --- |
| `start` | integer or null | The first line asked for; null for the whole file. |
| `end` | integer or null | The last; null for the whole file. |

### A range

| Field | Type | Meaning |
| --- | --- | --- |
| `start` | integer | Its first line. |
| `end` | integer | Its last line. |
| `commit` | string or null | The commit that last changed them; null when they are not committed yet. |

### A commit

| Field | Type | Meaning |
| --- | --- | --- |
| `commit` | string | Its id. |
| `time` | string or null | When it was committed. |
| `sessions` | array | The sessions that made it, as below; empty for one no session made. |

### A session

| Field | Type | Meaning |
| --- | --- | --- |
| `session` | string | Its id. |
| `name` | string | As `orch merge-order` names it. |
| `agent` | string | Its agent, such as `claude` or `codex`; `git`, `cloud` or `team` for the other kinds. A teammate's session whose record named the commit has the agent their record gives. |
| `kind` | string | `agent` (a session with hooks), `git` (plain git), `cloud` (a cloud agent's branch) or `team` (a teammate's branch). |
| `branch` | string | Its branch as the record has it. |
| `how` | string | `made`, `rebased`, `cherry-picked` or `squashed` (part of a squash merge of its branch). |
| `tied` | string | How the record tied the session's own commit to it: `reflog` (made in its worktree), `events` (in a worktree it shared, the only session with events then), `shared` (in a worktree it shared, given to each session there), `branch` (on a cloud agent's or a teammate's branch) or `record` (a teammate's record names it as their session's). |
| `its_commit` | string | The session's own commit that matched: this one when `made`, the one copied when `rebased` or `cherry-picked`, its branch's last commit when `squashed`. |
| `shared` | boolean | The session shared that commit with others. |
| `ticket` | string | Its ticket; empty for none. |
| `task` | string | Its task line; empty for none. Only with `--with-lines`. |

### A function's history

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `as_of` | string | When it was asked. |
| `of` | string | `function` |
| `repository` | object | The repository, as above. |
| `symbol` | string | The function or class asked for, as `path::name`. |
| `exists` | boolean | It is in the current commit. |
| `history` | boolean | The branch has a commit; false on a branch with none yet. |
| `changes` | array | The changes to its contract, as below, newest first. |
| `walked` | integer | The commits read. |
| `complete` | boolean | The history was read back to its start (the commit that added it, or the first of its files'). |
| `limited` | boolean | `--limit` cut it. |

### A change

| Field | Type | Meaning |
| --- | --- | --- |
| `commit` | string | The commit that made it. |
| `parent` | string or null | The commit it is compared with (its first parent); null for a repository's first commit. |
| `time` | string | When it was committed. |
| `change` | string | `signature`, `renamed`, `moved`, `removed` or `added`. |
| `symbol` | string or null | The function after the commit, as `path::name`; null when it was removed (or renamed with its old name kept, when the new name cannot be told). |
| `was` | string or null | The function before the commit; null when it was added. |
| `contract` | string | `breaking`, `review`, `compatible` or `none`; `compatible` for an addition. |
| `reasons` | array | Why, in short phrases made of parameter names. |
| `sessions` | array | The sessions that made the commit, as above. |
| `findings` | array | The findings it caused, as below. |

### A finding it caused

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | Its key, as `orch findings --json` gives it and `orch label` takes it. |
| `rule` | string | Its rule, `O1` to `O7` or `W1`. |
| `strength` | string | `strong`, `medium` or `weak`. |
| `what` | string | It in a few words, as `orch findings` says it. |
| `open` | boolean | It holds now. |
| `with` | array | The ids of the other sessions in it. |
