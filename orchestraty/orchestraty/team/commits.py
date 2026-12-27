"""Teammates' commits, named: what a record carries under ``share.commits: pushed``.

Going out (``pushed``), for each session a record shares: the commits this machine tied to that
session alone (made in its worktree while it was the one live there, or the only session with
events then: ``know.commitlog``) that the team remote has, the newest first, each with its patch
id. The remote has a commit when one of its remote-tracking refs here holds it (what it had at the
last push or fetch: no network), so an unpushed commit never goes. A commit given to several
sessions of a shared worktree is left out, since whose it is cannot be told. Ids only: never a
message, a diff, an author or a time. The gate (``team.seal``) then puts each id through the
grammar and the scanner and keeps the newest ``recordfile.MAX_COMMITS``.
"""
from orchestraty.know import commits as known
from orchestraty.team import grammar, recordfile

CHUNK = 500                     # session ids in one query
TIED = (known.REFLOG, known.EVENTS)     # how the record tied a commit to one session alone


def pushed(rec, common_dir, remote_name, session_ids):
    """{local session id: recordfile.Commits} of the sessions `session_ids`: each one's commits the
    team remote `remote_name` has, the newest first; a session with none is left out. `rec` is
    the record (read only)."""
    if not session_ids or not rec.has_table("session_commits"):
        return {}
    ids = sorted(set(session_ids))
    made = {}
    for at in range(0, len(ids), CHUNK):
        chunk = ids[at:at + CHUNK]
        for row in rec.db.execute(
                "SELECT session_id, commit_id, patch_id, commit_time FROM session_commits WHERE how IN (?, ?) "
                "AND session_id IN (%s)" % ",".join("?" * len(chunk)), TIED + tuple(chunk)):
            made.setdefault(row["session_id"], []).append((row["commit_time"], row["commit_id"], row["patch_id"]))
    there = on_remote(common_dir, remote_name, [c for rows in made.values() for _, c, _ in rows])
    out = {}
    for sid, rows in made.items():
        pairs = [(c, p if grammar.patch(p) else "") for _, c, p in sorted(rows, key=lambda r: (-r[0], r[1]))
                 if c in there]
        if pairs:
            out[sid] = recordfile.Commits(tuple(pairs))
    return out


def on_remote(common_dir, remote_name, commit_ids):
    """The commits of `commit_ids` that the remote `remote_name` has, as this repository last saw
    it: commits here, each held by one of its remote-tracking refs. Three local git commands, and
    none when there is nothing to ask about."""
    wanted = sorted({c for c in commit_ids if grammar.sha(c)})
    if not wanted:
        return set()
    rc, out = known.git(common_dir, ["for-each-ref", "--format=%(objectname)", f"refs/remotes/{remote_name}"])
    tips = sorted({t for t in out.decode("ascii", "replace").split() if grammar.sha(t)}) if rc == 0 else []
    if not tips:
        return set()
    rc, out = known.git(common_dir, ["cat-file", "--batch-check=%(objectname) %(objecttype)"],
                        ("\n".join(wanted) + "\n").encode("ascii"))
    if rc != 0:
        return set()
    asked = set(wanted)
    here = {p[0] for p in (line.split() for line in out.decode("ascii", "replace").splitlines())
            if len(p) == 2 and p[1] == "commit" and p[0] in asked}
    if not here:
        return set()
    rc, out = known.git(common_dir, ["rev-list", "--stdin"],
                        ("\n".join(sorted(here) + ["^" + t for t in tips]) + "\n").encode("ascii"))
    if rc != 0:
        return set()
    unpushed = set(out.decode("ascii", "replace").split())
    return {c for c in here if c not in unpushed}

