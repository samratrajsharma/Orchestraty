"""Which session made a commit, and which commits a session made, from the record and git.

The coordinator records each session's commits (know.commitlog, record schema 7): those made in
its worktree here, read from the worktree's HEAD reflog, and those on a cloud agent's or a
teammate's branch that are not on the default branch. Each has its patch id, and each session
the patch id of its whole range, from its base to its latest commit. A commit is then matched
to the sessions that made it in this order, and every answer says which step matched:

* ``commit``: the commit itself is one a session made;
* ``patch``: a session made a commit with the same change (the same patch id), as after a rebase
  or a cherry-pick;
* ``range``: the commit's change is a session's whole range, as after a squash merge.

The answers hold after the worktree or the branch is gone: they come from the record. They name
sessions, agents, branches, commits and times; never a message, a diff or who wrote a commit.
"""
import re
import subprocess
from dataclasses import dataclass

from orch_engine.ingest import git_command

from orchestraty import gitio, sessionkinds

COMMIT, PATCH, RANGE = "commit", "patch", "range"
REFLOG, EVENTS, SHARED, BRANCH = "reflog", "events", "shared", "branch"   # how the record tied it to the session
PATCH_FLAGS = ["--no-ext-diff", "--no-textconv", "--no-color", "--no-prefix"]
_HEX = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class Link:
    """A commit a session made: its id, patch id (empty for a merge), commit time and when it
    was recorded (both in ns), and how the record tied it to the session: ``reflog`` (made in
    the session's worktree while it was the one live there), ``events`` (the worktree was shared
    and only this session had events around the commit's time), ``shared`` (it was shared and
    several had; each is given it) or ``branch`` (on a cloud agent's or a teammate's branch)."""
    session: str
    repo_id: int
    commit: str
    patch_id: str
    commit_time: int
    recorded: int
    how: str


@dataclass(frozen=True)
class Range:
    """A session's whole range, from its base to its latest commit, and the patch id of it all."""
    session: str
    repo_id: int
    base: str
    tip: str
    patch_id: str
    recorded: int


@dataclass(frozen=True)
class Match:
    """A session that made a commit: the session, its agent, branch and kind (``agent`` for a
    session with hooks, else ``git``, ``cloud`` or ``team``), which step matched (``commit``,
    ``patch`` or ``range``), the session's own commit that matched (the range's tip for
    ``range``), how the record tied that commit to the session, and whether it was shared."""
    session: str
    agent: str
    branch: str
    kind: str
    matched: str
    commit: str
    how: str
    shared: bool


def kind_of(agent):
    """What kind of session an agent's is: ``agent`` for one with hooks, else its own kind."""
    return agent if agent in (sessionkinds.LEVEL0, *sessionkinds.REMOTE) else "agent"


def commits_of(record, session_id):
    """The commits the session made, as Links, oldest first ([] on a record before schema 7)."""
    if not record.has_table("session_commits"):
        return []
    found = record.db.execute("SELECT * FROM session_commits WHERE session_id = ? ORDER BY commit_time, rowid",
                              (session_id,))
    return [_link(r) for r in found]


def range_of(record, session_id):
    """The session's whole range, or None when it made no commit or the record is older."""
    if not record.has_table("session_ranges"):
        return None
    row = record.db.execute("SELECT * FROM session_ranges WHERE session_id = ?", (session_id,)).fetchone()
    return Range(row["session_id"], row["repo_id"], row["base"], row["tip"], row["patch_id"],
                 row["recorded"]) if row else None


def sessions_of(record, commit, git_dir=None, patch_id=None):
    """The sessions that made `commit`, as Matches: those that made the commit itself; if none,
    those that made a commit with its patch id; if none, those whose whole range has it. Its
    patch id is `patch_id`, or worked out with git in `git_dir` (a repository's .git folder or a
    shadow); with neither, only the commit itself is matched."""
    return sessions_of_commits(record, [commit], git_dir, {commit: patch_id} if patch_id is not None else None)[commit]


def sessions_of_commits(record, commit_ids, git_dir=None, patch_ids=None):
    """{commit: [Match]} for many commits at once, as sessions_of answers each. `patch_ids`
    ({commit: patch id}) gives patch ids already known; the others are worked out in `git_dir`
    when one is given, in one git run."""
    wanted = list(dict.fromkeys(commit_ids))
    out = {c: [] for c in wanted}
    if not record.has_table("session_commits"):
        return out
    left = []
    for c in wanted:
        out[c] = _matches(record, "SELECT * FROM session_commits WHERE commit_id = ?", c, COMMIT)
        if not out[c]:
            left.append(c)
    known = dict(patch_ids or {})
    unknown = [c for c in left if c not in known]
    if unknown and git_dir:
        known.update(patch_ids_in(git_dir, unknown))
    for c in left:
        patch = known.get(c) or ""
        if not patch:
            continue                                  # a merge has no patch id, and nothing to match it by
        out[c] = (_matches(record, "SELECT * FROM session_commits WHERE patch_id = ?", patch, PATCH)
                  or _range_matches(record, patch))
    return out


def patch_ids_in(git_dir, commit_ids):
    """{commit: patch id} from git patch-id --stable over each commit's own change, worked out
    in `git_dir`. A merge, an empty commit or one git cannot read has none."""
    wanted = [c for c in dict.fromkeys(commit_ids) if _HEX.fullmatch(c)]
    if not wanted:
        return {}
    rc, diff = git(git_dir, ["diff-tree", "--stdin", "-p", "--root", "-r"] + PATCH_FLAGS,
                   ("\n".join(wanted) + "\n").encode("ascii"))
    if rc != 0 or not diff:
        return {}
    rc, out = git(git_dir, ["patch-id", "--stable"], diff)
    if rc != 0:
        return {}
    pairs = (line.split() for line in out.decode("ascii", "replace").splitlines())
    return {c: p for p, c in (pair for pair in pairs if len(pair) == 2) if c in wanted}


def range_patch_id(git_dir, base, tip):
    """The patch id of all the change from `base` to `tip`, worked out in `git_dir`; "" when there
    is none (the same commit, no change, or git cannot read them)."""
    if not (_HEX.fullmatch(base or "") and _HEX.fullmatch(tip or "")) or base == tip:
        return ""
    rc, diff = git(git_dir, ["diff"] + PATCH_FLAGS + [base, tip])
    if rc != 0 or not diff:
        return ""
    rc, out = git(git_dir, ["patch-id", "--stable"], diff)
    parts = out.split()
    return parts[0].decode("ascii", "replace") if rc == 0 and parts else ""


def git(cwd, args, data=None):
    """(returncode, stdout as bytes) of a local git command in `cwd`, with the engine's safety
    options and `data` as its input; (None, b"") when git could not be run or took too long."""
    argv, env = git_command(list(args), cwd)
    for name in gitio.INHERITED:
        env.pop(name, None)
    env.update(GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    stdin = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
    try:
        proc = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, timeout=gitio.TIMEOUT,
                              creationflags=_NO_WINDOW, **stdin)
    except (OSError, subprocess.TimeoutExpired):
        return None, b""
    return proc.returncode, proc.stdout


def _link(row):
    return Link(row["session_id"], row["repo_id"], row["commit_id"], row["patch_id"], row["commit_time"],
                row["recorded"], row["how"])


def _session(record, sid):
    s = record.session(sid)
    return (s["agent"], s["branch"]) if s else ("", "")


def _matches(record, sql, value, matched):
    out = []
    for row in record.db.execute(sql + " ORDER BY commit_time, session_id", (value,)).fetchall():
        agent, branch = _session(record, row["session_id"])
        out.append(Match(row["session_id"], agent, branch, kind_of(agent), matched, row["commit_id"], row["how"],
                         row["how"] == SHARED))
    return out


def _range_matches(record, patch):
    if not record.has_table("session_ranges"):
        return []
    out = []
    for row in record.db.execute("SELECT * FROM session_ranges WHERE patch_id = ? ORDER BY session_id",
                                 (patch,)).fetchall():
        agent, branch = _session(record, row["session_id"])
        tip = record.db.execute("SELECT how FROM session_commits WHERE session_id = ? AND commit_id = ?",
                                (row["session_id"], row["tip"])).fetchone()
        how = tip["how"] if tip else BRANCH
        out.append(Match(row["session_id"], agent, branch, kind_of(agent), RANGE, row["tip"], how, how == SHARED))
    return out
