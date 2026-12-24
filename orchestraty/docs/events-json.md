# `orch events --json`

What changes in the record, as a stream of JSON lines for other tools: sessions started and ended, findings opened and resolved, notes written, delivered and withdrawn, declarations made, claims made and ended, and when each session's branch was ready and when it was merged. It reads the record without changing it; there is no server and no socket.

```bash
orch events --json                  # every change the record has logged, then end (the same as --once)
orch events --json --since 2h       # those from two hours ago on
orch events --follow --json         # the changes from now on, as they come (polls about once a second)
orch events --follow --since 10m    # the last ten minutes, then the new ones, as text
```

`--since` takes an ISO 8601 time (`2026-10-22T09:30:00Z` in UTC, or without `Z` in local time, or just a date), seconds since the epoch, or a time ago: `30s`, `10m`, `2h`, `1d`. Without `--json`, each event is one line of text: its local time, its kind and what it is about. The JSON is ASCII: other characters are written as `\uXXXX` escapes, so it reads the same whatever encoding a reader assumes.

The record's own write methods log each change as it happens (record schema 3; claims from schema 4; teammates' records from schema 6), so the stream is in the order the record learned of the changes. A record brought up from an older schema logged the history it already had, in time order, when it was upgraded; withdrawals from before then had no time and are not in it.

## Schema 1

Each line is one JSON object, and its `schema` field gives the schema number. This page describes schema 1. The promise is the one [`orch status --json`](status-json.md) makes: within one schema number, fields are only added, never removed, renamed or changed in type or meaning, so a reader should ignore the fields it does not know.

Every event has:

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | `1` |
| `id` | integer | The change's place in the log; it only grows. A reader that keeps the last `id` it saw misses nothing. |
| `event` | string | What happened, one of the kinds below. |
| `time` | string | When, in UTC, as `YYYY-MM-DDTHH:MM:SSZ`. |
| `ts` | integer | The same, in nanoseconds since the epoch. |
| `session` | string or null | The session it is about: the one that started, ended, declared or claimed, or the one a note is for. Null for findings. |

What each kind adds. The session, finding or note is described as the record has it when the event is read; a field is left out when the record no longer has what it describes.

| `event` | Its time | Fields it adds |
| --- | --- | --- |
| `session_started` | The session's first event (or its first after it had ended) | `agent`, `worktree`, `branch`, as in [`orch status --json`](status-json.md#session) |
| `session_ended` | Its last event | `agent`, `worktree`, `branch`; `ended`: why, as the session's `note` says it, while the session has not come back |
| `finding_opened` | When the coordinator opened it, or opened it again | `finding` (its key), `rule`, `strength`, `symbol`, `file`, `sessions`, `changer`, `receiver`, as in [an overlap](status-json.md#overlap); `latent` (boolean) |
| `finding_resolved` | When it stopped holding | as `finding_opened` |
| `note_written` | When the note was put in its slot for the agent's hook | `finding` (the key it is about), `note` (its id), `note_kind` (`edit`: before an edit of a file, or of any file in a claimed folder; `next`: with the next tool result; `stop`: at the end of a turn; `wake`: wakes a waiting session), `rule`; for a note about a claim, `claim` (its number) instead of `rule`, and `finding` is `claim|<number>`; for a note about a teammate's claim, `finding` is `tclaim|<digest>`, the same each time their record is read, with neither `rule` nor `claim` |
| `note_delivered` | When the hook handed this copy to the recipient | as `note_written` |
| `note_withdrawn` | When it was taken back, before the agent saw it | as `note_written` |
| `declared` | When the agent declared | `paths`, `symbols`, `until`, as in [declared](status-json.md#declared) |
| `claimed` | When the claim was made | `claim` (its number); `claim_kind`, `target`, `file`, `hard`, `until`, as `kind`, `target`, `file`, `hard` and `until` in [claims](status-json.md#claims) |
| `claim_ended` | When it was released, expired or its session ended | as `claimed`; `ended`: why, `released`, `expired` or `session ended` |
| `team_sent` | When this machine sent its record of a repository to teammates | `team_sent` (its number); `remote`, `store` (`ref`: its own ref on the remote, or `branch`: the records branch), `seq` (the record's sequence number), `result` (`pushed`, `unchanged`, or why not, as `stale: ...`, `refused: ...`, `failed: ...` or `held: ...`), `sessions` and `withheld` (how many sessions it holds, and how many values were held back from it) |
| `team_withheld` | When a value was held back from a record before it was sent | `withheld` (its number); `field` (which field of the record) and `rule` (what caught it). Never the value. |
| `team_dropped` | When a teammate's record was read and not admitted | `remote`, `person`, `device` (whose record); `why`: the reason, while that writer's record is still not admitted |
| `branch_ready` | When the coordinator first saw the session's branch pushed: a remote-tracking branch of the same name, of any remote, holding its latest commit; else when the session ended or went on to another branch; for a cloud agent's or a teammate's branch, when the coordinator first saw it | `agent`, `worktree`, as in `session_started`; `branch`: the session's branch, as its `branch` says it (`origin/<name>` for a cloud agent's or a teammate's); `commit`: the branch's latest commit then; `how`: `pushed`, `ended`, `seen` (a cloud agent's or a teammate's branch) or `merged` (merged before any of those: the time and `commit` of its `branch_merged`) |
| `branch_merged` | When the coordinator first saw the branch's work on the default branch | `agent`, `worktree`, `branch`, as `branch_ready`; `commit`: the branch's latest commit, which is now on the default branch or whose changes are; `how`: `merge` (a merge commit took it in), `fast-forward`, `rebase` (each of its commits is there as a copy), `squash` (all of them as one commit; a branch of one commit copied there is a squash too) or `unknown` (its changes are there, but edited on the way); `into`: the default branch's ref that holds it, as `main` or `origin/main`; for a cloud agent's or a teammate's branch, `<remote>/HEAD`, that remote's default branch as last fetched |

The last three come with teammates' records (record schema 6), and are logged only in repositories where team sync is on.

`branch_ready` and `branch_merged` are logged once each for each session's branch, by the coordinator, when it first sees them: it looks on its level-0 timer (`level0_seconds`, 5 seconds by default), and only at the branches whose refs moved. The default branch is the one `refs/remotes/<remote>/HEAD` names, else `main` or `master`. A branch with no commit of its own is neither ready nor merged, and nor is one moved back onto the default branch (reset to it) with none left; a session on the default branch has no branch to merge. A merge made on the host is seen once the repository has fetched it (its `origin/main` moved), and a cloud agent's once the shadow repository has. A merge made while no coordinator ran is found at the next one's first pass, while the branch is still there. A branch deleted before the coordinator saw its merge stays unmerged here, and so does one ready more than 30 days ago.

The same note ID can have more than one `note_written` event. If several messages share a slot and one is taken back, the remaining messages are written again. Count distinct IDs to count messages. When one copy reaches the recipient, other copies of the same message can be cleared. The delivery event names the copy the hook took.

A note's text is never part of an event, and neither is a declaration's task line.
