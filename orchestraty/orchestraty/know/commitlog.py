"""The commits each session makes, as the coordinator records them (record schema 7).

A session that works in a worktree on this machine makes its commits there, and git notes each
move of the worktree's HEAD in its reflog (``logs/HEAD`` in the worktree's git folder). Each pass
looks at that file with one stat, and reads only when it changed: the lines added since, and only
whole ones, since git may be writing the last. A line counts when git made a commit there (a
commit, an amend, a merge commit, a cherry-pick, a revert, a rebase's picks, ``git am``) while the
session was live. Of each line only the two commit ids, its time and git's own name for the action
are read: never the message, nor who made it.

When live sessions share a worktree, a commit goes to the one with events within
``EVENTS_AROUND`` seconds of its time; when several had events then, to each, marked shared; when
none had, to none, since whose it was cannot be told. A cloud agent's or a teammate's branch is
read from its shadow repository instead: its commits that are not on the default branch, read
again when its tip moves.

Each commit gets its patch id, and each session the patch id of its whole range, from its base to
its latest commit, so that know.commits can match a rebase, a cherry-pick or a squash merge back.
"""
import os
import re

from orchestraty import sessionkinds
from orchestraty.know import commits
from orchestraty.livemap import snapshots

NS = 1_000_000_000
EVENTS_AROUND = 60                  # seconds: a session's events this near a commit say it made it
MAX_BRANCH_COMMITS = 500            # a branch read from elsewhere: its newest commits, at most
REBASE_PICKS = (b"pick", b"reword", b"edit", b"squash", b"fixup", b"continue")
_HEX = re.compile(rb"[0-9a-f]{40}|[0-9a-f]{64}")
_GITDIR = re.compile(r"gitdir:\s*(.+)")


def made_a_commit(message):
    """Whether a reflog line's message (bytes) says git made a commit there. Only git's own name
    for the action, before the first ": ", is looked at (and, for a merge or a pull, whether git
    made a merge commit or moved forward); the rest is the commit's subject, never kept."""
    action, sep, rest = message.partition(b": ")
    if not sep:
        return False
    if action == b"commit" or action.startswith(b"commit ("):
        return True                                       # a commit, the first one, an amend, a merge's
    if action in (b"cherry-pick", b"revert", b"am") or action.startswith((b"cherry-pick (", b"revert (")):
        return True
    if action.startswith((b"rebase", b"pull --rebase", b"pull -r")):
        opened, closed = action.rfind(b"("), action.endswith(b")")
        return opened >= 0 and closed and action[opened + 1:-1] in REBASE_PICKS
    if action.startswith(b"merge ") or action == b"pull" or action.startswith(b"pull "):
        return rest.startswith(b"Merge made by")         # a fast-forward made no commit
    return False


def parse_line(line):
    """(time in seconds, commit id) of a reflog line (bytes, without its newline) for a commit git
    made there, else None."""
    head, tab, message = line.partition(b"\t")
    fields = head.split(b" ")
    if not tab or len(fields) < 4:
        return None
    new, when = fields[1], fields[-2]
    if not (_HEX.fullmatch(new) and when.isdigit()) or not new.strip(b"0") or not made_a_commit(message):
        return None
    return int(when), new.decode("ascii")


def reflog_path(worktree):
    """The HEAD reflog of a worktree: logs/HEAD in its git folder, .git or the folder a linked
    worktree's .git file names; "" when it has none."""
    dotgit = os.path.join(worktree, ".git")
    if os.path.isdir(dotgit):
        return os.path.join(dotgit, "logs", "HEAD")
    try:
        with open(dotgit, encoding="utf-8") as fh:
            m = _GITDIR.match(fh.read(4096).strip())
    except (OSError, UnicodeDecodeError):
        return ""
    if not m:
        return ""
    gitdir = m.group(1).strip()
    if not os.path.isabs(gitdir):
        gitdir = os.path.normpath(os.path.join(worktree, gitdir))
    return os.path.join(gitdir, "logs", "HEAD")


class CommitLog:
    """The coordinator's recorder of sessions' commits: record_pass() once a pass. `patch_ids` and
    `range_patch_id` work patch ids out with git (know.commits'), and can be replaced in tests."""

    def __init__(self, patch_ids=commits.patch_ids_in, range_patch_id=commits.range_patch_id, log=None):
        self.patch_ids, self.range_patch_id, self.log = patch_ids, range_patch_id, log
        self._reflogs = {}          # worktree (normcase) -> its HEAD reflog's path
        self._read = {}             # reflog path -> (file identity, size and time, offset read to)
        self._followed = {}         # session id -> the session as last seen live, for a last read once it ends
        self._branches = {}         # session id -> (tip, base) of a branch read from elsewhere, as last recorded
        self._ranges = {}           # session id -> (base, tip) of its range, as last recorded
        self._repos = {}            # repository id -> its common dir

    def record_pass(self, record, sessions, branches, now_ns):
        """Record what is new since the last pass: the commits of each session with a working copy
        here, from its worktree's reflog, and of each cloud agent's or teammate's branch in
        `branches` ({session id: (shadow git folder, tip)}, as the live map keeps them). With no
        new reflog line and no branch moved, this is one stat a worktree and nothing else. What
        was read counts as read only once it is in the record: if the record cannot be written,
        the same lines are read again at the next pass, and the coordinator's pass goes on.
        Returns the ids of the sessions whose commits were recorded now: a commit moves a branch
        on without changing a file, so the coordinator works their repositories' findings out again."""
        live = {sid: s for sid, s in sessions.items() if s.get("state") == "live" and s.get("worktree")
                and s.get("agent") not in sessionkinds.REMOTE}
        ended = [s for sid, s in self._followed.items() if sid not in live]   # a last read once a session ends
        groups = {}
        for s in list(live.values()) + ended:
            groups.setdefault(os.path.normcase(os.path.normpath(s["worktree"])), []).append(s)
        found, reads, tried = [], {}, {}
        for key, group in sorted(groups.items()):
            entries, read = self._new_entries(key, group[0]["worktree"])
            reads.update(read)
            if entries:
                found += [(s, commit, when * NS, how, None) for s, commit, when, how in
                          _attribute(record, sorted(group, key=lambda s: s["id"]), entries)]
        moved = []
        for sid, s in sorted(sessions.items()):
            if s.get("agent") in sessionkinds.REMOTE and s.get("state") == "live" and sid in branches:
                rows, mark = self._branch_commits(s, *branches[sid])
                tried.update(mark)
                if rows is not None:
                    found += rows
                    moved.append((s, branches[sid]))
        ranges = {}
        try:
            if found or moved:
                ranges = self._store(record, found, moved, now_ns)
        except Exception:
            if self.log is not None:
                self.log.exception("the commits sessions made could not be recorded: they are read again")
            return set()
        self._read.update(reads)
        self._branches.update(tried)
        self._ranges.update(ranges)
        self._followed = live
        return {row[0]["id"] for row in found} | {s["id"] for s, _ in moved}

    # the reflog of one worktree
    def _new_entries(self, key, worktree):
        """([(time in seconds, commit id)], {path: read state}) of the whole lines added to the
        worktree's reflog since the last read; nothing when the file did not change (one stat) or
        is gone."""
        path = self._reflogs.get(key) or reflog_path(worktree)
        if not path:
            return [], {}
        self._reflogs[key] = path
        try:
            st = os.stat(path)
        except OSError:
            return [], {}                                 # the worktree is gone: what was read stays recorded
        ident, stamp = (st.st_dev, st.st_ino), (st.st_size, st.st_mtime_ns)
        known = self._read.get(path)
        if known is not None and known[0] == ident and known[1] == stamp:
            return [], {}
        offset = known[2] if known is not None and known[0] == ident and known[2] <= st.st_size else 0
        try:
            with open(path, "rb") as fh:
                fh.seek(offset)
                data = fh.read()
        except OSError:
            return [], {}
        whole = data[:data.rfind(b"\n") + 1]              # a line git is still writing waits for the next pass
        return ([e for e in map(parse_line, whole.splitlines()) if e is not None],
                {path: (ident, stamp, offset + len(whole))})

    # a branch read from elsewhere
    def _branch_commits(self, session, git_dir, tip):
        """(rows, {session id: (tip, base)}) of a cloud agent's or teammate's branch when its tip or
        base moved; rows is None when neither moved, or git could not list them (tried once a
        tip: read again when it moves)."""
        sid, base = session["id"], session.get("base_commit") or ""
        if not tip or not base or self._branches.get(sid) == (tip, base):
            return None, {}
        rc, out = commits.git(git_dir, ["log", "--format=%H %ct", f"--max-count={MAX_BRANCH_COMMITS}", tip, "^" + base])
        if rc != 0:
            return None, {sid: (tip, base)}
        rows = []
        for line in out.decode("ascii", "replace").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].isdigit():
                rows.append((session, parts[0], int(parts[1]) * NS, commits.BRANCH, git_dir))
        return rows, {sid: (tip, base)}

    # into the record
    def _store(self, record, found, moved, now_ns):
        """Add the commits not recorded yet, with their patch ids, and bring each changed session's
        range up to date; returns {session id: (base, tip)} of the ranges recorded."""
        wanted = {}
        for s, commit, when, how, git_dir in found:
            wanted.setdefault((s["id"], commit), (s, when, how, git_dir or self._common_dir(record, s.get("repo_id"))))
        if wanted:
            held = set()
            ids = sorted({c for _, c in wanted})
            for at in range(0, len(ids), 500):
                chunk = ids[at:at + 500]
                held.update(tuple(r) for r in record.db.execute(
                    "SELECT session_id, commit_id FROM session_commits WHERE commit_id IN (%s)"
                    % ",".join("?" * len(chunk)), chunk))
            wanted = {k: v for k, v in wanted.items() if k not in held}
        patch = {}
        for git_dir in sorted({v[3] for v in wanted.values() if v[3]}):
            patch.update(self.patch_ids(git_dir, sorted({c for (_, c), v in wanted.items() if v[3] == git_dir})))
        latest = {}                                       # session id -> its newest commit among the new ones
        for (sid, c), (s, when, _, git_dir) in wanted.items():
            if sid not in latest or when >= latest[sid][1]:
                latest[sid] = (c, when, s, git_dir)
        touched = {sid: (s, git_dir, c, when) for sid, (c, when, s, git_dir) in latest.items()}
        for s, (git_dir, tip) in moved:
            touched[s["id"]] = (s, git_dir, tip, None)
        ranges = {}                                       # worked out before the record's lock is taken
        for sid, (s, git_dir, newest, when) in sorted(touched.items()):
            ranges.update(self._range(record, s, git_dir, newest, when))
        with record.transaction():
            record.db.executemany(
                "INSERT OR IGNORE INTO session_commits (session_id, repo_id, commit_id, patch_id, commit_time, "
                "recorded, how) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(sid, s.get("repo_id") or 0, c, patch.get(c, ""), when, now_ns, how)
                 for (sid, c), (s, when, how, _) in wanted.items()])
            record.db.executemany(
                "INSERT OR REPLACE INTO session_ranges (session_id, repo_id, base, tip, patch_id, recorded) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(sid, repo_id, base, tip, patch_id, now_ns) for sid, (repo_id, base, tip, patch_id) in ranges.items()])
        return {sid: (base, tip) for sid, (_, base, tip, _) in ranges.items()}

    def _range(self, record, session, git_dir, newest, when):
        """{session id: (repository id, base, tip, patch id)} of the session's whole range, from its
        base to its latest commit, when either moved since it was last recorded; else {}. The latest
        is `newest` (made at `when`, in ns) unless the record holds a later one; for a branch read
        from elsewhere (`when` None), its tip."""
        sid, base = session["id"], session.get("base_commit") or ""
        if not base or snapshots.is_snapshot(base) or not git_dir:
            return {}                                     # a folder with no commit to start from
        tip = newest
        if when is not None:
            row = record.db.execute("SELECT commit_id, commit_time FROM session_commits WHERE session_id = ? "
                                    "ORDER BY commit_time DESC, rowid DESC LIMIT 1", (sid,)).fetchone()
            if row is not None and row["commit_time"] > when:
                tip = row["commit_id"]
        if not tip or self._ranges.get(sid) == (base, tip):
            return {}
        return {sid: (session.get("repo_id") or 0, base, tip, self.range_patch_id(git_dir, base, tip))}

    def _common_dir(self, record, repo_id):
        if repo_id not in self._repos:
            self._repos = {r["id"]: r["common_dir"] for r in record.repos()}
        return self._repos.get(repo_id, "")


def _attribute(record, group, entries):
    """[(session, commit, time in seconds, how)] for reflog entries of one worktree, among the
    sessions that work there (oldest entries first, each commit once)."""
    out, seen = [], set()
    for when, commit in entries:
        if commit in seen:
            continue                                      # a pick that kept its commit, read twice
        seen.add(commit)
        holders = [s for s in group if _live_at(s, when)]
        if len(holders) == 1:
            out.append((holders[0], commit, when, commits.REFLOG))
            continue
        near = _with_events(record, holders, when) if holders else []
        how = commits.EVENTS if len(near) == 1 else commits.SHARED
        out += [(s, commit, when, how) for s in near]
    return out


def _live_at(session, when):
    """Whether the session was live at `when` (seconds), as far as the record says."""
    if when < session["started"] // NS:
        return False
    return session.get("state") == "live" or when <= -(-session["last_seen"] // NS)


def _with_events(record, holders, when):
    """The sessions among `holders` with events within EVENTS_AROUND seconds of `when`."""
    ids = [s["id"] for s in holders]
    lo, hi = (when - EVENTS_AROUND) * NS, (when + EVENTS_AROUND + 1) * NS
    found = {r[0] for r in record.db.execute(
        "SELECT DISTINCT session_id FROM events WHERE session_id IN (%s) AND ts >= ? AND ts < ?"
        % ",".join("?" * len(ids)), ids + [lo, hi])}
    return [s for s in holders if s["id"] in found]
