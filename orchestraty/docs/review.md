# `orch review`

Reviewing is now the slow part of working with agents. `orch review` lists a repository's open branches with the one to review first at the top. It says why each branch is where it is, using only facts about the code: what each branch changes, how many places call what it changes, what no test calls, the findings it shares with other branches, how big it is, and whether other branches are built on it.

```bash
orch review                   # the open branches of the repository you are in
orch review --repo ~/src/shop # those of another repository (a folder inside it)
orch review --json            # the same facts as JSON
```

The dashboard (`orch ui`) shows the same list in its Review view, for each repository it shows: the branches in order, each with its reasons, its risk and its facts, and how the risk is counted. It decides nothing. Its endpoint is `GET /api/review`.

It reads the record and git, and changes neither. It runs no tests and no together check, and makes no network call: the same record and the same git give the same list. On a large record (70 sessions, 15,000 findings and 100,000 changes, in a repository with 20 open branches), it ranks the open branches in under 2 seconds, once the code graph of the default branch is built: the first run in a repository builds it, and keeps it. On Windows, where a process takes longer to start, the 50 or so git commands it runs can add a second or more.

## What it says

```text
Open branches in shop, highest review risk first (the default branch: origin/main):

1. feat/drop-currency  risk 42
   2 breaking changes with 4 callers; overlaps asha's feat/refunds on charge() (strong); 2 changed functions no test calls
   tip 3f2a9c1e, base 8d41b07a; 3 files, +40 -12 lines; last change 2026-05-04 10:12; Claude Code (2 sessions)

2. asha's feat/refunds  risk 12
   overlaps feat/drop-currency on charge() (strong); feat/refund-ui is based on it; 1 caller of the other code it changes
   tip 77c0e4d2, base 8d41b07a; 2 files, +18 -3 lines; last change 2026-05-03 17:40; a teammate's branch (Codex)

3. feat/refund-ui  risk 0
   nothing the formula counts: no breaking change, shared finding or untested function
   based on asha's feat/refunds: review that first
   tip 0b9d33a1, base 77c0e4d2; 1 file, +25 -0 lines; last change 2026-05-04 09:02; Codex (1 session)
```

Each branch shows its rank and risk, the facts that put it there (in the formula's order), the branch it is based on (if any), and then its tip, its base, its size, when it last changed and which agents worked on it. A branch is named as `orch merge-order` names it: a branch here by its name, a cloud agent's by its remote and name, and a teammate's by their name and the branch. The list ends with the formula. A branch whose tip could not be read is named at the end.

## The formula

A branch's risk is the sum of these points:

| Fact | Points | For |
| --- | --- | --- |
| `breaking` | 10 | each breaking change it makes (a removed function or class counts) |
| `breaking_callers` | 2 | each place in the repository that calls a function or class with a breaking change |
| `other_callers` | 1 | each place that calls another function or class it changes |
| `untested` | 4 | each changed function or method that no test calls |
| `shared_strong` | 6 | each strong open finding it shares with another open branch |
| `shared_medium` | 3 | each medium open finding it shares with another open branch |
| `shared_weak` | 1 | each weak open finding it shares with another open branch |
| `based_on_it` | 5 | each open branch based on it |
| `hundred_lines` | 1 | each full 100 lines it changes, added and removed, from its base to its tip |

The highest risk comes first. Branches with the same risk are ordered by their last change, oldest first (it has waited longest), and then by name. Nothing in the formula is about people: no author, and nothing counted per person.

## What the facts mean

- **An open branch** is a session's branch whose work is not on the default branch yet. That covers the branches the sessions here worked on (Claude Code, Codex, Antigravity, plain git), live or ended, while the branch still exists; the branches of cloud agents with a live session (`orch remote on`), at their tip as last fetched; and teammates' branches (`orch team on`), at their tip as team sync last saw it. A branch is not listed once the default branch holds its tip, or once merging it would leave the default branch as it is (a squash or rebase merge). A teammate's branch is not listed once team sync finds it merged. A branch with no commit of its own is not listed: uncommitted work is on no branch yet.
- **The default branch** is the remote's default as this clone has it (`origin/HEAD`, else another remote's `HEAD`, else `origin/main` or `origin/master`), the local branch of that name (else `main` or `master`), and the remote's default as the cloud fetch last saw it.
- **Its base** is where the branch leaves the default branch. For a stacked branch, it is the newest commit it shares with the branch it is based on. Its size, its files and the changes counted are those from its base to its tip, so a stacked branch counts only its own work.
- **Its changes** are what the record has of its sessions' changes (the files and the functions and classes, each with its contract: breaking, compatible, added or removed), for the files that still differ from its base to its tip. When two sessions changed the same function, the stronger contract counts.
- **Callers** are the places in the repository, at the branch's base, that call a changed function or class or inherit from it, as the live map's index of that commit finds them: each line that does counts once. A function the branch adds has none.
- **No test calls it** when no caller is in a test file, as the engine tells them apart: `test_*.py`, `*_test.py`, `conftest.py`, `tests.py`, `*.test.js` or `*.spec.ts` and their kin, or any file in a `tests`, `test` or `__tests__` folder. When the branch changes test files, its tests are counted in its own copy of the code, so a test it adds counts. A removed function is never counted as untested.
- **A shared finding** is an open finding of the overlap rules (`orch findings`) whose sessions are on two or more open branches.
- **Stacked:** a branch is based on another when it holds that branch's tip, or when its first session started on a commit of that branch's own work.

## What it shows, and what it never does

It shows what the record holds and git has: paths, functions and classes, contracts and the engine's reasons, rule ids, sessions, agents, branches, commit ids, line counts and times. It never shows the code, a diff, a commit message, a prompt, a command or its output, a task line (`orch team task`), an author or an email.

Refs are read where they are, and so is the code at each branch's base: the live map's index of that commit, read through the engine's parse cache in the state folder, and added to it when it is not there yet. Every other git command (the walks, the trial merges, the diffs) runs in a scratch repository in the state folder (`branches/`), which reads the repository's objects and the cloud fetch's through Git's alternates, so the trees a trial merge makes are written there, and nothing that the repository's own config names (a filter, a merge driver) and none of its hooks runs. The scratch repository is removed when the answer is ready, and one that an interrupted run left behind is removed by the next run an hour later.

## Schema 1

`orch review --json` prints one JSON object, and its `schema` field gives the schema number. This page describes schema 1. The promise is the one [`orch status --json`](status-json.md) makes: within one schema number, fields are only added, never removed, renamed or changed in type or meaning, so a reader should ignore the fields it does not know. Times are in UTC, as `YYYY-MM-DDTHH:MM:SSZ`.

### Top level

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `as_of` | string | When it was read. |
| `repository` | object | `name` and `common_dir` (its git folder) of the repository. |
| `defaults` | array | The default branch as the repository and the cloud fetch know it, as below. |
| `formula` | array | The formula, a fact each, in the order the risk adds them, as below. |
| `branches` | array | The open branches, highest risk first, as below. |
| `unread` | array | The branches whose tip could not be read, as below. |

### A default branch

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Such as `origin/main`, `main` or `origin/HEAD` (the cloud fetch's). |
| `commit` | string | Its tip. |

### A formula entry

| Field | Type | Meaning |
| --- | --- | --- |
| `fact` | string | The fact's name, as in the table above. |
| `points` | integer | The points for each one. |
| `for` | string | What is counted, in words. |

### A branch

| Field | Type | Meaning |
| --- | --- | --- |
| `rank` | integer | 1 for the branch to review first. |
| `key` | string | `local:<branch>` for a branch here; the session id for a cloud agent's or a teammate's. |
| `kind` | string | `local`, `cloud` or `team`. |
| `name` | string | The branch as `orch merge-order` names it. |
| `branch` | string | The branch as the record has it: `<remote>/<branch>` for a cloud agent's or a teammate's. |
| `sessions` | array of strings | The sessions that worked on it, oldest first. |
| `agents` | array of strings | Their agents, such as `claude` or `codex`; for a cloud agent's branch, `cloud`. |
| `live` | boolean | One of its sessions is live. |
| `tip` | string | Its tip. |
| `base` | string | Its base, as above; empty when it shares no commit with the default branch. |
| `last_change` | string or null | Its tip's commit time; null when it cannot be read. |
| `risk` | integer | The formula's sum. |
| `parts` | array | Each fact of the formula for this branch, as below, in the formula's order. |
| `why` | string | The facts that put it where it is, in words. |
| `size` | object | Its size, as below. |
| `files` | array | The files its sessions changed that still differ from its base to its tip, as below. |
| `symbols` | array | The functions and classes they changed, as below. |
| `untested` | array of strings | The changed functions and methods no test calls, as `path::name`. |
| `shared` | array | The open findings it shares with other open branches, as below. |
| `parent` | object or null | The open branch it is based on, as below; null for none. |
| `children` | array | The open branches based on it, as below. |
| `unread` | array of strings | What could not be read of it, such as its callers when the code at its base cannot be indexed. |

### A part

| Field | Type | Meaning |
| --- | --- | --- |
| `fact` | string | The fact's name. |
| `count` | integer | How many the branch has. |
| `points` | integer | `count` times the fact's points. |

### Its size

| Field | Type | Meaning |
| --- | --- | --- |
| `files` | integer | Files that differ from its base to its tip (for a teammate's branch, in the part still to merge). |
| `added` | integer | Lines added. A binary file's lines count 0. |
| `removed` | integer | Lines removed. |

### A file

| Field | Type | Meaning |
| --- | --- | --- |
| `path` | string | Its path in the repository. |
| `status` | string | `A` (added), `M` (modified) or `D` (deleted), as the record has it. |

### A symbol

| Field | Type | Meaning |
| --- | --- | --- |
| `symbol` | string | The function or class, as `path::name`. |
| `kind` | string | `added`, `modified`, `removed` or `moved`. |
| `contract` | string | `breaking`, `review`, `compatible` or `none`. |
| `reasons` | array of strings | The engine's reasons, such as `parameter currency removed`. |
| `file` | string | Its file. |
| `moved_from` | string | Where it was before it moved; empty when it did not. |
| `type` | string | `function`, `method` or `class`; empty when the engine has none for it. |
| `callers` | integer | The places that call it, or inherit from it, at the branch's base. |
| `tests` | integer | Those of them in test files; for a branch that changes test files, counted in its own copy of the code. |

### A shared finding

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | The finding's key, as `orch findings --json` gives it and `orch label` takes it. |
| `rule` | string | `O1` to `O7`, `W1` or `S1`. S2, a branch built on another, is no shared finding: the branch's `parent` and `children` say it. |
| `strength` | string | `weak`, `medium` or `strong`. |
| `symbol` | string | The function or class it is about, as `path::name`; empty for one about a file. |
| `file` | string | The file it is about; empty for one about a function only. |
| `with` | array | The other open branches it is shared with, as below. |

### Another branch

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | Its key. |
| `name` | string | Its name. |

### A branch not read

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Its name. |
| `why` | string | What could not be read, such as `its tip cannot be read`. |
