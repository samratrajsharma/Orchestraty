# `orch why`

When an agent or a person gets a note, `orch why` says why, from the facts the record already holds: what was found and why it has its strength, the change, the two sessions, where they meet, what has happened since, what would settle it, and how to label it. It also makes labelling quicker and fairer: everything `orch label` needs to judge a finding is on one page.

```bash
orch why 3                    # the finding orch findings numbered 3 (its numbers hold for 24 hours)
orch why "O3|a.py::charge|1a2b...|3c4d...|c.py"   # a finding by its key
orch why                      # the newest open findings of the repository you are in, a paragraph each
orch why 3 --json             # the same facts as JSON
orch why 3 --with-lines       # task lines and label reasons too, which only a terminal shows otherwise
```

The dashboard (`orch ui`) shows the same facts in a finding's view, under Why, beside the buttons that label it; each finding in its list of overlaps opens there. It gives no task line and no label's reason, and no number: it changes nothing in the state folder. Its endpoint is `GET /api/why/<key>`.

A number is one `orch findings` gave in the last 24 hours; after that, `orch why` says so, as `orch label` does, and takes the finding's key. With no finding, it explains the open findings of the repository you are in (or the folder project, for a folder that is not a git repository), the most recently first seen first, at most five, leaving out the latent ones as `orch findings` does. Each finding shown gets its short number, as `orch findings` gives them. On a large record (70 sessions, 15,000 findings and 100,000 changes, in a repository with 20 open branches), it answers in under 300 ms.

## What it says

For one finding, in this order:

1. **What was found.** The rule and what it finds, its strength, and why it has that strength: an O1 is weak because two sessions changing one file may never meet in it; a TypeScript O3 or O4 is medium because a use needs import evidence and calls are not resolved (a heuristic); an O3 or O4 from a teammate's record alone is medium; a latent finding says that the session it affects is not changing that file yet, and will hear before its first edit there.
2. **The change.** The function or class, the kind of change (modified, removed, moved), whether it keeps its callers working, the reasons the engine gave (they say how the calls pass their arguments, such as `parameter amount renamed to total`), and where it moved, if it did. For two sessions that both changed something (O1, O2, O5, O7), what each did. For S1, the commits of the branch the session builds on that changed it.
3. **The sessions.** The one that made the change and the one it affects, or the two it is about: each with its agent, its branch (named as `orch merge-order` names it), whether it is a session here, a cloud agent's branch or a teammate's, whether it is live, what it declared or claimed it would change while the finding held, its ticket, and its task line.
4. **Where they meet.** Each call site as `file:line`, with the function it is in and whose copy it is in; for a caller left behind (O6), as the base commit has it. References only, never the code.
5. **What happened since.** First seen; each note written for a session, taken by its hook, or withdrawn before it was taken; seen again after it had stopped holding; resolved; the together check's latest result for the two sessions, if one ran; the labels given.
6. **What would settle it**, in one line: update these calls, or merge one branch first, in merge order's words (once the branch that made the change is merged, that it is, and that the other needs the update before it merges); agree on one version, on a route's method and path, or on who changes what; a worktree of its own.
7. **How to label it**, as `orch label` takes it.

With no finding, each finding gets a short paragraph: its number, rule and strength, who changed what and where the other uses it, when it was first seen and what became of its notes, what would settle it, and its `orch label` line.

## What it shows, and what it never does

`orch why` reads the record without ever changing it. The only file it may write is the state folder's `finding-numbers.json`, where `orch findings` keeps its short numbers, when it gives a finding its number.

It shows what the record holds: paths, functions, the engine's reasons, rule ids, sessions, agents, branches and times. Never the code, a diff, a note's text, a command or its output. Of the together check it shows the result, when it ran, and the files whose changes conflict, never the command or what it printed.

A task line (`orch team task`, or a teammate's record), the task an agent gave when it declared its work, and the reason a label was given are people's words. The text shows them on a terminal, and when its output goes to a file or another program only with `--with-lines`; `--json` has them only with `--with-lines`. They are never put into a note.

## Schema 1

`orch why --json` prints one JSON object, and its `schema` field gives the schema number. This page describes schema 1. The promise is the one [`orch status --json`](status-json.md) makes: within one schema number, fields are only added, never removed, renamed or changed in type or meaning, so a reader should ignore the fields it does not know. Times are in UTC, as `YYYY-MM-DDTHH:MM:SSZ`. A field that does not apply to a finding's rule is empty (`""` or `[]`).

### Top level

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `as_of` | string | When it was read. |
| `asked` | string or null | The number or key given; null for the newest open findings. |
| `repository` | object | `name` and `common_dir` of the repository the finding is in, or of the one you are in. |
| `findings` | array | The finding asked for, or the newest open ones of the repository you are in (at most five): each as below. |

### A finding

| Field | Type | Meaning |
| --- | --- | --- |
| `number` | integer or null | Its short number, which `orch label` takes for 24 hours; null when the state folder could not keep it. |
| `key` | string | Its key, the same for as long as it holds. |
| `repository` | string | The repository's short name. |
| `rule` | string | `O1` to `O7`, `W1`, `S1` or `S2`. |
| `rule_name` | string | The rule in a few words, such as `the same function`. |
| `rule_means` | string | What the rule finds. |
| `symbol` | string | The function or class it is about, as `path::name`; empty for O1, W1 and S2. |
| `file` | string | The file it is about: for O3 and O4 the file that uses the change; empty for W1. |
| `strength` | string | `weak`, `medium` or `strong`. |
| `strength_why` | array of strings | Why it has that strength; a second sentence says why it is latent, when it is. |
| `latent` | boolean | The session it affects is not changing the file that uses the change yet: not listed as an overlap, and told before its first edit of that file. |
| `heuristic` | boolean | A TypeScript finding: a use needs import evidence, and calls are not resolved. |
| `state` | string | `open` or `resolved`. |
| `what` | string | What it is about, in the words of `orch findings`. |
| `change` | object | The change, as below. |
| `sessions` | array | The session that made the change, then the one it affects (for O6, only the one that made it); for the other rules, the two it is about. Each as below. |
| `where` | array | Where they meet, as below. |
| `first_seen` | string | When the coordinator first saw it. |
| `last_seen` | string | When it last saw it hold. |
| `resolved` | string or null | When it stopped holding; null while it holds. |
| `history` | array | What happened since, oldest first, as below. |
| `settle` | string | What would settle it, in one line. |
| `label_with` | string | How to label it, as `orch label` takes it. |

### The change

| Field | Type | Meaning |
| --- | --- | --- |
| `symbol` | string | O3, O4, O6 and S1: the function or class that changed, as the other session's code finds it; O2 and O7: the one both changed or named; O5: the route's handler. |
| `file` | string | The file it is in. |
| `kind` | string | O3, O4, O6 and S1: `modified`, `removed` or `moved`. |
| `contract` | string | O3, O4 and O6: whether the change keeps its callers working, as the engine judged it in that session's copy: `breaking`, `review`, `compatible` or `none`; empty when the record no longer has it. S1: as the engine judged the commits of the branch the session builds on. |
| `reasons` | array of strings | O3, O4 and O6: the reasons the engine gave that the uses run into; they say how the calls pass their arguments. S1: the reasons its contract changed. |
| `moved_to` | string | Where it moved, as `path::name`, if it did. |
| `route` | string | O5: the route's method and path, such as `POST /refunds`. |
| `worktree` | string | W1: the folder both sessions work in. |
| `by` | array | O1, O2, O5 and O7: what each session did, as below. |
| `commits` | array of strings | S1: the commits of the branch the session builds on that changed it, which its copy lacks, oldest first; empty for the other rules. |

### What each session did

| Field | Type | Meaning |
| --- | --- | --- |
| `session` | string | The session's id. |
| `kind` | string | O1: `added`, `modified`, `deleted` or `changed`; O2: `modified`, `moved` or `removed`; O5: `added`, `removed` or `changed`; O7: `declared` or `claimed`. |
| `contract` | string | O2: as in the change above, for this session's copy. |
| `reasons` | array of strings | O2: the reasons the engine gave for this session's copy. |
| `moved_to` | string | O2: where this session moved it, if it did. |
| `from` | string | O5: the method and path the route had before this session changed it to this one. |
| `to` | string | O5: the method and path this session changed it to. |
| `named` | string | O7: what the session named, when it is broader than what the two share (a folder that holds the file, say). |

### A session

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | The session's id. |
| `role` | string | `changer`: it made the change; `receiver`: it is affected; `both`: one of the two the finding is about. |
| `agent` | string | `claude`, `codex`, `antigravity`, `git` (plain git), `cloud` or `team`; empty when the record no longer has the session. |
| `agents` | array of strings | A teammate's branch only: the agents their record says work on it. |
| `branch` | string | Its branch. |
| `name` | string | How `orch merge-order` names it: its branch, `asha's feat/refunds` for a teammate's, or `session 1a2b3c4d` without one. |
| `kind` | string | `here` (a session on this machine), `cloud` (a cloud agent's branch) or `team` (a teammate's branch). |
| `live` | boolean | Whether it is live. |
| `worktree` | string | A session here: the worktree it works in. |
| `declared` | array | What it declared it would change while the finding held (the MCP tool `declare`), as below; empty for a teammate's branch. |
| `claimed` | array | What it claimed while the finding held (`orch claim`), as below; for a teammate's branch, the claims their record shares. |
| `ticket` | string | Its ticket, from `orch team task` or a teammate's record. |
| `task` | string | Its task line, from `orch team task` or a teammate's record: only with `--with-lines`. |

### What a session declared

| Field | Type | Meaning |
| --- | --- | --- |
| `paths` | array of strings | The files and folders it declared. |
| `symbols` | array of strings | The functions and classes it declared, as `path::name`. |
| `since` | string | When it declared them. |
| `until` | string | When the declaration ends. |
| `task` | string | The task the agent gave in its own words: only with `--with-lines`. |

### What a session claimed

| Field | Type | Meaning |
| --- | --- | --- |
| `kind` | string | `file`, `symbol` or `area` (a folder). |
| `target` | string | What it claimed: a path, or a function as `path::name`. |
| `file` | string | The file a claimed function is in. |
| `hard` | boolean | Whether it is a hard claim. |
| `since` | string | When it was made. |
| `until` | string | When it expires. |
| `ended` | string or null | When it was released or its session ended; null otherwise. |
| `informs` | boolean | A teammate's claim, shared by their record: it only informs here. |

### Where they meet

| Field | Type | Meaning |
| --- | --- | --- |
| `what` | string | `use`: a use in a function of the other session's copy; `import`: the file imports it (for a removed function, an import that fails as the file loads; for TypeScript, the import a use needs); `caller`: a caller left behind, as the base commit has it (O6); `definition`: where each session's copy defines it (O2), or the function S1 is about when no use of it is named; `route`: where each defines the route (O5); `file` (O1); `item`: what was declared or claimed (O7); `folder` (W1). |
| `file` | string | The file, or for W1 the folder. |
| `line` | integer or null | The line, counted from 1; null where there is none. |
| `in` | string | The function or class it is in, or for a definition or a route, its name. |
| `session` | string | The session whose copy it is in; empty for a caller as the base commit has it. |

### What happened since

| Field | Type | Meaning |
| --- | --- | --- |
| `time` | string | When. |
| `event` | string | `finding_opened` (first seen, or seen again), `finding_resolved`, `note_written` (put in its slot for the session's hook), `note_delivered` (the hook handed it to the session), `note_withdrawn` (taken back before the session saw it), `together_checked`, or `labelled`. |
| `again` | boolean | `finding_opened`: seen again after it had stopped holding. |
| `session` | string | Note events: the session the note is for. |
| `note` | integer | Note events: the note's id, as in [`orch events --json`](events-json.md). |
| `note_kind` | string | Note events: `edit`, `next`, `stop` or `wake`, as in [`orch events --json`](events-json.md). |
| `result` | string | `together_checked`: the latest result of the together check for the two sessions: `passes together`, `fails together`, `fails alone`, `conflict`, `timed out` or `error`. |
| `conflicts` | array of strings | `together_checked`: the files whose changes conflict. |
| `verdict` | string | `labelled`: `real`, `harmless` or `false`. |
| `why` | string | `labelled`: the reason given, only with `--with-lines`. |
