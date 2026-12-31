# What agents can ask: why, provenance and branch_brief

Orchestraty's MCP server (`orch mcp`) answers an agent's questions before it edits: `check_before_edit`, `who_is_changing`, `my_overlaps`, `status`, and the tools that declare and claim work. Three more give an agent the answers `orch why`, `orch blame` and `orch brief` give you in a terminal:

| Tool | Asks | Answers from |
| --- | --- | --- |
| `why` | the evidence behind a note this session got | `orch why` ([why.md](why.md)) |
| `provenance` | who changed a line, some lines or a function lately, and what it caused | `orch blame` ([blame.md](blame.md)) |
| `branch_brief` | a short summary of this session's own branch, for its pull request | `orch brief` ([brief.md](brief.md)) |

Each one answers for the session the server's folder names, as the other tools do. A tool says when it cannot tell which session calls. Then give it `session`: the absolute path of the folder you work in, or your session's id. All three only read, and are marked read-only.

## What never reaches an agent

The three tools answer from what the record holds and git has, as the commands do, with these differences:

- **Names are cleaned.** Files, functions, branches, folders and finding keys are cleaned as notes clean them, before any sentence is made of them. No session's words reach another session's agent through them.
- **No task line at all.** That includes the asking session's own line and the one it declared. A label is given by its verdict, never its reason.
- **Never shown:** a note's text, a commit message, a diff or an author.
- **Nothing is written.** The record is not changed, and no finding gets a number as it does in `orch why` or `orch brief` in a terminal. The finding's key names it instead, and `why` takes that key.

## why

```json
{"name": "why", "arguments": {}}
{"name": "why", "arguments": {"finding": "O3|a.py::charge|A|B|c.py"}}
```

With no argument, it takes the finding of the latest note that reached this session. With `finding`, it takes the finding with that key, as `my_overlaps` or `check_before_edit` gives it. Either way, the finding must be one the session is part of. Any other is refused with one plain sentence:

```text
The finding O6|a.py::charge|A is not about this session: why explains only the findings this session is part of (my_overlaps lists them, each with its key).
```

The answer is what `orch why <finding>` says:
- the rule and why it has its strength;
- the change;
- the sessions;
- where they meet (each place as a file and a line);
- what happened since;
- what would settle it.

It never says how to label the finding: labelling is your user's verdict. Asked with no key, it starts by saying which note it explains:

```text
The latest note this session got (edit, 2026-12-27 16:03 UTC) is about this finding.
O3 strong, open: a.py::charge -> c.py
...
What would settle it
  Update these calls in c.py (leaving that argument out works with both forms, where it was optional). Or merge feat-a first: feat-b uses charge in a.py, which feat-a changed.
```

Its structured content:

| Field | Meaning |
| --- | --- |
| `session` | The asking session. |
| `asked` | The key it was given, cleaned; `""` for the latest note. |
| `note` | The note it explains: `kind` and `delivered` (a UTC time); null when the session got none about this finding. Never its text. |
| `finding` | The finding as `orch why --json` gives it ([why.md](why.md)), its names cleaned, with `number` null and no `label_with`. |
| `more` | `places` and `events`: how many places and earlier events are left out (it shows at most 20 of each, keeping the first event). |
| `coordinator` | Whether the coordinator is running. |

## provenance

```json
{"name": "provenance", "arguments": {"path": "a.py", "line": 12}}
{"name": "provenance", "arguments": {"path": "a.py", "line": 12, "end": 30}}
{"name": "provenance", "arguments": {"path": "a.py", "symbol": "charge"}}
```

For a line or a range of up to 200 lines, it runs git blame on the file as your worktree has it, and gives the commits that last changed those lines, newest first. For each commit it names the sessions and agents that made it, as `orch blame` matches them: by the commit itself, or by its change after a rebase, a cherry-pick or a squash. Lines not committed yet are said to be so.

The findings those changes caused are the findings in the record about the functions and classes that hold the lines. Of those, it keeps the ones whose change is one of those sessions'. For a function, it also gives the latest changes to its contract, as `orch blame path::name` tells them. Latent findings are left out.

```text
a.py line 1 (in charge): the commits that changed it lately, newest first, as your worktree has it.
- fd3b7e188b12, 2026-12-27 16:03 UTC: session A (Claude Code, branch feat-a), made
The findings those changes caused:
- strong O3, a.py::charge -> c.py with session B: open (why takes its key O3|a.py::charge|A|B|c.py)
- strong O6, a.py::charge: 1 caller left behind: open (why takes its key O6|a.py::charge|A)
```

Give a line or a function, not both. Its structured content:

| Field | Meaning |
| --- | --- |
| `path` | The file, from the repository's top. |
| `symbol` | The function, as `path::name`; `""` for lines. |
| `lines` | `start` and `end` of the lines asked about; null for a function. |
| `functions` | The functions and classes that hold the lines, innermost first. For a function, the function itself. |
| `commits` | The commits that last changed them, newest first, at most 20. Each has `commit`, `time`, `lines` (its ranges, as `[start, end]`) and `sessions`: each session's `session`, `name`, `agent`, `kind`, `branch` and `how` (`made`, `rebased`, `cherry-picked` or `squashed`). |
| `uncommitted` | The ranges not committed yet, as `[start, end]`. |
| `contract` | For a function, the latest changes to its contract, at most 6. Each has `commit`, `time`, `change` (`signature`, `renamed`, `moved`, `removed` or `added`), `symbol`, `was`, `contract`, `reasons` and `sessions`. |
| `findings` | The findings those changes caused, the open ones first, at most 20. Each has `key`, `rule`, `strength`, `what`, `open`, and `with` (the other sessions). |
| `more` | `commits`, `changes` and `findings`: how many more there were. |
| `coverage` | What the analysis covers: static calls inside functions only. |

## branch_brief

```json
{"name": "branch_brief", "arguments": {}}
```

The brief of the branch the asking session's worktree has checked out, as `orch brief` prints it, for its agent to put in the pull request's description. It is in Markdown, under 40 lines, and every line names its source.

The difference from the terminal: there is no task line in it, the session's own included, and each finding is named by its key, not a number. A worktree with no branch checked out has no brief. Its structured content is the brief as `orch brief --json` gives it ([brief.md](brief.md)), with these changes:
- names are cleaned, and no session has a `line`;
- each finding's `number` is null;
- each list holds at most 20 entries, and a file's functions and commits at most 6;
- it adds `more`, how many entries each list leaves out (the merge plan's as `plan.after`, `plan.together` and `plan.update`), and `session`, the asking session.

## Size

An answer's text is at most 9000 characters, the most a note slot holds. A longer one is cut at a line, and its last line says so. Its structured content is at most 30000 characters as JSON: its longest lists are halved until it fits, and `cut` is then true. For the whole of it, run the command in a terminal.
