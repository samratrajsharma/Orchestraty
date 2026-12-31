# Teammates' commits, named (`share.commits`)

`orch blame` names the session, agent and branch behind a commit your own sessions made, because this machine saw them make it. A teammate's commit was made on their machine. With `share.commits: pushed` in the repository's team policy, each teammate's record also carries the ids of their sessions' commits that the remote already has. Your `orch blame` and `orch brief` can then name their session, agent and branch too. That also holds once their branch is merged or deleted, and for a copy of one of their commits made by a rebase or a cherry-pick.

```text
$ orch blame pkg/billing.py:1
pkg/billing.py:1, on main:
  1  05c941476ebd

05c941476ebd (Wed 23 Dec 2026 10:00): alice's feat/refunds (Claude Code through team sync, session team-bdf), made as its teammate's record says
```

It is off unless the policy says so: `none` is the default.

## Turn it on

1. Add the key under `share` in `.orchestraty/policy.yml` and merge it to the remote's default branch, where team sync reads the policy:

   ```yaml
   share:
     commits: pushed           # none (the default) or pushed
   ```

   `orch team check` checks the file in your working copy first. Any value but `none` or `pushed` keeps sync off, and the check names the line.
2. Each teammate runs `orch team on` again. The policy now allows more than they agreed to (`share.commits: none to pushed`), and nothing more is shared until they agree. A teammate's machine also keeps teammates' commit ids only once it has agreed, since it applies its own policy to what it reads.
3. `orch team preview` shows the record this machine would send. Under the record's bytes, it lists, for each session, the commit ids that would go. `orch team preview --json` gives them in full under `commits`.

## What goes

For each session the record shares, on a branch the remote has, the record lists two things for each of its commits that the remote already has: the commit id and its patch id (git's `patch-id --stable` of the commit's own change, or nothing for a merge).

- **Only commits the remote has.** A commit counts as on the remote when one of this clone's remote-tracking refs for the team remote holds it, as of the last push or fetch. Orchestraty makes no network call to check. A commit you have not pushed never goes, and it is listed in a later record once it is pushed.
- **Only commits made by that one session.** These are the commits this machine tied to the session from its worktree's history of HEAD, or, in a worktree several sessions shared, from the only session with events at the time. A commit given to each of several sessions is left out, because whose it is cannot be told.
- **Ids only.** A commit's message, diff, author and time never go. The record has no field for them.
- **At most 50 a session, the newest.** The record says how many more there are (`more`). They go through the same grammar and secret scanner as every other field. A value that is not a commit id is withheld with its commit, and `orch team preview` lists it under withheld.

In `record.json` (format 1), a session's entry gains one key, written only when it has commits to list:

```json
"commits": {"ids": [["<commit id>", "<patch id, or empty>"]], "more": 0}
```

As with every record, everyone who can read the team remote can read these ids. See [SECURITY.md](../../SECURITY.md#between-teammates).

## What a teammate's machine does with them

It reads them as it reads the rest of the record, through the incoming gate. A commit id or patch id out of its grammar drops the whole record, as any field out of its grammar does. A session not pushed keeps none. If its own policy does not say `pushed`, it drops them and counts them under `policy:commits` in `orch status`.

It keeps each commit in its record (`team_commits`, record schema 8), with:

- its patch id;
- the teammate's branch;
- their handle and device;
- the session id their record gives;
- the session's agent kind.

They stay after the teammate's branch is merged, after it is deleted, and after the commit drops out of the newest 50.

`orch blame` and `orch brief` match a commit to it:

- by its id: **made as its teammate's record says**;
- or by its patch id: **rebased** or **cherry-picked from its commit …**.

The session is named as `orch merge-order` names a teammate's branch (`alice's feat/refunds`, or `your feat/refunds on another machine` for one of your own other devices), with the agent their record gives. In `orch blame --json`, its `tied` is `record` and its `agent` is that agent. Where a record names who made a commit, Orchestraty's own guess from walking the teammate's branch (`tied`: `branch`) gives way to it.

## Older versions

The record stays format 1, so an older Orchestraty keeps reading it:

- **A record with commits.** It drops that key it does not know, in each session that has it, counts it (`unknown-field` in `orch status`), and reads the rest of the record as before.
- **A policy with `share.commits`.** It does not know the setting, so the setting grants nothing there. `orch team check` says so.

This version's record is schema 8. The coordinator brings an older record up to date when it opens it, and keeps every row. An older Orchestraty's commands still read a schema 8 record. Its background process, which writes the record, says to upgrade, as it does for any newer schema.

## Turn it off

- **For everyone:** set `share.commits: none` on the default branch.
- **For yourself only:** in your config.json, add `"narrow": {"commits": "none"}` to the repository's team entry, or run `orch team off`.

From the next record on, no commit ids go. Ids already sent stay in your record ref's history on the remote until it is compacted, and in the records of teammates who read them.
