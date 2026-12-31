# `orch merge-plan`

One command for every open branch: what each changed, where they overlap, the order to merge them in, and the check to run after each step. It advises; you merge. It never merges, rebases or runs anything.

```bash
orch merge-plan                    # the repository you are in
orch merge-plan --repo ~/src/shop  # the repository holding that folder
orch merge-plan --short            # one line per branch, in order
orch merge-plan --json             # the same facts as JSON
```

The dashboard (`orch ui`) shows the same plan in its Merge plan view: the steps in order, each with what it changes, its check and the branches to update after it, and branches that each use what the other changes as one step to merge together. It merges nothing. Its endpoint is `GET /api/merge-plan`.

The open branches are those [`orch review`](review.md) reads: the branches the sessions here worked on, cloud agents' branches (`orch remote on`) and teammates' (`orch team on`), whose work is not on the default branch yet. A branch already merged, by a merge commit, a fast-forward, a squash or a rebase, is left out. It reads the record and git, as `orch review` does, and changes neither: git runs in a scratch repository in the state folder, removed when it ends, so no hook or filter program of the repository runs. It makes no network call, runs no model and uses no randomness: the same record and git give the same plan. On a large record (70 sessions, 15,000 findings and 100,000 changes, in a repository with 20 open branches), it plans them in under 2 seconds, once the code graph of the default branch is built, as for `orch review`. On Windows, where a process takes longer to start, the 50 or so git commands it runs can add a second or more.

## The plan

```text
Merge plan for shop, into main: 4 open branches in 3 steps. It advises; you merge.

1. feat/pay (Claude Code; ready Wed 23 Dec 10:15)
   changes 2 files: a.py and b.py (added)
     charge in a.py: breaking (parameter currency removed), used by c.py::bill and tests/test_pay.py::test_charge
   then run your tests, at least tests/test_pay.py: they call what it changes
   then update feat/bill before it merges: it uses charge in a.py, which feat/pay changes
   then update feat/pay-docs before it merges: it is based on feat/pay

2. feat/bill and feat/ship, together: feat/ship uses bill in c.py, which feat/bill changes; feat/bill uses ship in d.py, which feat/ship changes. Merge them together, or agree first.
   feat/bill changes 1 file: c.py
     bill in c.py: breaking (new required parameter total), used by d.py::ship
   feat/ship changes 1 file: d.py
     ship in d.py: review (default of mode changed), used by c.py::bill
   then run `pytest -q`, the together check's command for this repository

3. feat/pay-docs (Codex)
   changes 1 file: docs/pay.md
   then run your tests (no test calls what it changes)
```

## The order

- **A parent before its children.** A branch made on top of another (stacked work) comes after it.
- **What changes before what uses it.** A branch that changes something comes before the branches that use it: the rule [`orch merge-order`](../README.md) gives, an open finding O3 or O4 (a file one branch's session is changing uses what the other's broke or removed), made a full order across all the open branches.
- **A cycle is one step.** Branches that must each come before the other, by either rule, are merged in one step: merge them together, or agree first. The step says why they go together.
- **Ties.** Among the branches that can go next: the one with fewer overlaps first (the open findings it shares with other open branches), then the one ready earlier (pushed, its session ended, or first seen, as [`orch events`](events-json.md) logs `branch_ready`), then by name.

`orch merge-order` keeps its own output: pairs of sessions, one line each.

## Each step

- **The branch:** its name (its branch; a teammate's by their name and the branch), its agents, and when it was ready.
- **What it changes:** its files, and its contract changes (a function or class whose signature changed in a way that breaks callers or is worth a review, or that was removed), each with the places that call it at the branch's base.
- **What to do right after it:** the together check's command, when the together check is on for the repository (`orch together on`, `orch together set "<command>"`). Otherwise, run your tests: the step names the test files that call the functions the branch changes, or says that none does.
- **Which later branches to update before they merge, and why:** those that use what it changes, and those based on it.

`--short` gives one line per branch, numbered by step; branches merged together share a step:

```text
1. feat/pay
2. feat/bill, together with feat/ship (or agree first)
2. feat/ship, together with feat/bill (or agree first)
3. feat/pay-docs
```

With two or more branches open, [`orch digest`](digest.md) gives the same lines in its merge plan section.

## What it shows, and what it never does

It shows paths, functions and classes, contract verdicts and their reasons, rule ids, sessions, agents, branches, commit ids and times. It never shows a prompt, file contents, a diff, a commit message, a task line, a command's output, an author or an email. Nothing ranks, scores or counts people: the order follows the code.

## Schema 1

`orch merge-plan --json` prints one JSON object, and its `schema` field gives the schema number. This page describes schema 1. The promise is the one [`orch status --json`](status-json.md) makes: within one schema number, fields are only added, never removed, renamed or changed in type or meaning, so a reader should ignore the fields it does not know. Times are in UTC, as `YYYY-MM-DDTHH:MM:SSZ`.

### Top level

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `as_of` | string | When the plan was made. |
| `repository` | object | The repository, as below. |
| `defaults` | array | The refs of the default branch the open branches are measured against, as below. |
| `together` | object | The together check for this repository, as below. |
| `branches` | integer | The open branches. |
| `steps` | array | The steps, as below, in the order to take them. |
| `unread` | array | The branches that could not be read, as below. |

### The repository

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Its name. |
| `common_dir` | string | Its git folder, shared by all its worktrees. |

### A default branch

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | The ref, such as `origin/main`, `main`, or `origin/HEAD` as the shadow repository has it. |
| `commit` | string | Its commit. |

### The together check

| Field | Type | Meaning |
| --- | --- | --- |
| `on` | boolean | It is on for this repository, with a command. |
| `command` | string | Its command; empty when it is off. |

### A step

| Field | Type | Meaning |
| --- | --- | --- |
| `step` | integer | Its number, from 1. |
| `together` | boolean | Its branches are to be merged together, or agreed on first: a cycle. |
| `why_together` | array | For a cycle, why each of its branches must come after another of them, as below; empty otherwise. |
| `branches` | array | Its branch, or the branches of a cycle, as below. |
| `check` | object | What to run right after it, as below. |
| `update` | array | The later branches to update before they merge, as below. |

### Why they go together

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | The branch that must come after the other. |
| `name` | string | Its name. |
| `of` | object | The other branch, as below. |
| `uses` | array | What of the other's changes it uses, as `path::name`; empty when it is based on it. |
| `based_on` | boolean | It is based on the other. |

### A branch

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | `local:<branch>` for a branch here, the session id for a cloud agent's or a teammate's. |
| `name` | string | As `orch merge-order` names it: its branch, a teammate's by their name and the branch. |
| `kind` | string | `local`, `cloud` or `team`. |
| `branch` | string | Its branch as the record has it. |
| `sessions` | array | The ids of the sessions that worked on it. |
| `agents` | array | Their agents, such as `claude` or `codex`; a teammate's as their record shares them. |
| `live` | boolean | One of its sessions is live. |
| `tip` | string | Its tip. |
| `base` | string | Where its work starts: where it leaves the default branch, or its parent's commit it is based on. |
| `ready` | string or null | When it was ready (pushed, its session ended, or first seen); null when the record does not say. |
| `overlaps` | integer | The open findings it shares with other open branches. |
| `parent` | object or null | The open branch it is based on, as below; null for none. |
| `files` | array | The files it changes, as below. |
| `contracts` | array | Its contract changes, as below. |

### A branch it names

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | The branch's key, as above. |
| `name` | string | Its name. |

### A file

| Field | Type | Meaning |
| --- | --- | --- |
| `path` | string | Its path in the repository. |
| `status` | string | `A` added, `M` changed or `D` deleted. |

### A contract change

| Field | Type | Meaning |
| --- | --- | --- |
| `symbol` | string | The function or class, as `path::name`. |
| `kind` | string | `modified`, `moved`, `removed` or `added`. |
| `contract` | string | `breaking` or `review`; a removal whatever it says. |
| `reasons` | array | Why, in short phrases made of parameter names. |
| `used_by` | array | The functions and classes that call it, or inherit it, at the branch's base, as `path::name`. |

### The check after it

| Field | Type | Meaning |
| --- | --- | --- |
| `together` | boolean | Run the together check's command. |
| `command` | string | That command; empty when the together check is off. |
| `test_files` | array | The test files that call what the step's branches change; with the together check off, run your tests, at least these. |

### A branch to update

| Field | Type | Meaning |
| --- | --- | --- |
| `key` | string | The later branch. |
| `name` | string | Its name. |
| `why` | array | Why, as below. |

### Why it updates

| Field | Type | Meaning |
| --- | --- | --- |
| `of` | object | The branch of this step it depends on, as above. |
| `uses` | array | What of that branch's changes it uses, as `path::name`; empty when it is based on it. |
| `based_on` | boolean | It is based on that branch. |

### A branch not read

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Its name. |
| `why` | string | What could not be read of it. |
