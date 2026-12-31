"""When each session's branch was ready, and when its work reached the default branch.

A session's branch is **ready** when it was first pushed: when the coordinator first sees a
remote-tracking branch of the same name (``refs/remotes/<remote>/<branch>``, of any remote) that
holds the session's latest commit, the tip of its branch. A branch not pushed while its session
lived is ready when the session ended or went on to another branch, and one merged before either
is ready then. A cloud agent's or a teammate's branch (``sessionkinds.REMOTE``) is ready when the
coordinator first saw it.

It is **merged** when its tip became an ancestor of the default branch, or, for a squash or a
rebase merge, when the default branch holds the branch's changes, worked out as ``team/merged.py``
does for teammates' branches (a trial merge, then patch ids). How:

* ``merge``: a merge commit brought the tip in;
* ``fast-forward``: the default branch's first parents lead back to the tip;
* ``rebase``: each of the branch's commits is there as a commit of its own;
* ``squash``: the branch's whole change is there as one commit (a branch of one commit copied
  there counts as a squash: the two look the same);
* ``unknown``: its changes are there, but not as its patches (they were edited on the way).

A branch with no commit of its own is neither: its tip is still the session's base, or a commit
the default branch held that it was moved back onto (reset to), or, for a plain-git session that
comes after another session on the same branch (its worktree, once that session ended), what
that session left. A branch whose tip moved onto the default branch counts as what it was: merged
when its work as last seen is on the default branch (it was rebased onto its own merge), else not.

The default branch is the one ``refs/remotes/<remote>/HEAD`` names (origin's first), else
``main`` or ``master``, where one of them is; the local branch of that name and every remote's
count. A session on the default branch has no branch to merge. A cloud agent's branch merges into
its remote's default branch as last fetched (``origin/HEAD``), and a teammate's as the team code
found it (``coordinator.team``), as that remote's default branch.

The coordinator follows them on its level-0 timer (``Watch``). It stats the ref files a branch's
answer depends on (its own, its remote-tracking branches, the default branch's, ``packed-refs``
and the config) and runs no git while none of them moved. When some did, it reads them from the
files and asks git once for that branch: one ``rev-list --ancestry-path`` from the tip says
whether a remote-tracking branch and the default branch hold it, and how a merge got it. Only
when a ref of the default branch moved and does not hold the tip does the squash and rebase check
follow, for that ref alone; a teammate's branch is looked at only when its session ends. All of
it within a time budget for each pass: what does not fit waits for the next. Each finding goes
into the record's change log once, as ``branch_ready`` or ``branch_merged`` (``orch events``
shows them), with its branch, commit and how in the change's ``finding_key`` column, as JSON:
the record's schema is the same. A trial merge's trees go into a scratch object store in the
state folder (``merges/``), removed when the pass ends, or, for a cloud agent's or a teammate's
branch, into the shadow repository; never into the user's repository.

A merge made while no coordinator ran is found at the next one's first pass, while the branch is
still there. A branch deleted before the coordinator saw its merge stays unmerged here, and one
ready more than ``FOLLOW_DAYS`` ago and not merged is no longer followed.
"""
import json
import os
import re
import sqlite3
import subprocess
import time

from orch_engine.ingest import check_ownership, git_command

from orchestraty import config, gitio, remote, sessionkinds
from orchestraty.team import merged as ladder

READY, MERGED = "branch_ready", "branch_merged"
KINDS = (READY, MERGED)
READY_HOW = ("pushed", "ended", "seen", "merged")
MERGED_HOW = ("merge", "fast-forward", "squash", "rebase", "unknown")
FOLLOW_DAYS = 30                    # a branch ready this long ago, and not merged, is no longer followed
BUDGET_SECONDS = 0.25               # branches looked at in one pass, at most this long ...
MIN_PER_PASS = 4                    # ... and at least this many of those whose refs moved
RETRY_SECONDS = 60                  # a branch git failed on is looked at again this much later
FOLDER = "merges"                   # the trial merges' scratch object store, in the state folder
DEFAULT_NAMES = ("main", "master")  # where no remote's HEAD names the default branch
NS = 1_000_000_000
_OID = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_REMOTE = re.compile(r'^[ \t]*\[[ \t]*remote[ \t]+"([^"\\\r\n]+)"[ \t]*\]', re.I | re.M)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LOCAL, _CLOUD, _TEAM = "local", sessionkinds.CLOUD, sessionkinds.TEAM


# ------------------------------------------------------------------------------- what the record holds
def detail(change):
    """What a branch_ready or branch_merged change holds: {"branch", "commit", "how"}, and for
    branch_merged "into", the default branch it reached ({} when it cannot be read)."""
    try:
        data = json.loads(change["finding_key"] or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def recorded(record):
    """{(session id, branch): {kind: (ts, detail)}}: the first branch_ready and branch_merged of
    each session's branch in the record's change log."""
    if not record.has_table("changes"):
        return {}
    out = {}
    rows = record.db.execute("SELECT ts, kind, session_id, finding_key FROM changes WHERE kind IN (?, ?) "
                             "ORDER BY id", KINDS)
    for row in rows:
        d = detail(row)
        branch = d.get("branch")
        if isinstance(branch, str) and branch:
            out.setdefault((row["session_id"], branch), {}).setdefault(row["kind"], (row["ts"], d))
    return out


# ------------------------------------------------------------------------------- refs, from their files
def _stat(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _ref_name(name):
    """Whether `name` is a ref name this module reads: refs/..., with no empty, dot or odd part."""
    parts = name.split("/")
    return (len(parts) >= 3 and parts[0] == "refs" and "\\" not in name and ":" not in name
            and all(p and not p.startswith(".") and not p.endswith(".lock") and "\0" not in p for p in parts))


class _Refs:
    """The refs of one git folder, read from its files: a loose ref, else ``packed-refs``. A
    reftable repository has no such files: its refs are listed with one git call each time
    ``reftable/tables.list`` changes."""

    def __init__(self, gitdir, run):
        self.gitdir = gitdir
        self.reftable = os.path.isdir(os.path.join(gitdir, "reftable"))
        self._run = run                     # (args, cwd) -> (returncode, stdout): the counted git
        self._packed = (False, {})          # (stat of packed-refs when read, {ref: commit})
        self._config = (False, ())          # (stat of config when read, remote names)
        self._listed = (False, {}, {})      # reftable: (stat of tables.list, {ref: commit}, {ref: target})

    def path(self, ref):
        return os.path.join(self.gitdir, *ref.split("/"))

    def stat(self, ref):
        return None if self.reftable else _stat(self.path(ref))

    def shared(self):
        """The stats of what every ref here can depend on: packed-refs, config, and the reftable list."""
        names = ["packed-refs", "config"] + ([os.path.join("reftable", "tables.list")] if self.reftable else [])
        return tuple(_stat(os.path.join(self.gitdir, name)) for name in names)

    def value(self, ref, depth=0):
        """The commit `ref` names: "" when there is no such ref, None when it cannot be read just
        now (a file being replaced, or one that ends in half a line)."""
        if self.reftable:
            listed = self._listing()
            return None if listed is None else listed[0].get(ref, "")
        path = self.path(ref)
        try:
            with open(path, "rb") as fh:
                data = fh.read(4096)
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            return self._packed_refs().get(ref, "")
        except OSError:
            return self._packed_refs().get(ref, "") if os.path.isdir(path) else None
        text = data.decode("ascii", "replace").strip()
        if text.startswith("ref: "):
            target = text[5:].strip()
            return self.value(target, depth + 1) if depth < 5 and _ref_name(target) else ""
        return text if _OID.match(text) and data.endswith(b"\n") else None

    def symref(self, ref):
        """The ref a symbolic ref names ("" for none)."""
        if self.reftable:
            listed = self._listing()
            return "" if listed is None else listed[1].get(ref, "")
        try:
            with open(self.path(ref), "rb") as fh:
                text = fh.read(4096).decode("utf-8", "replace").strip()
        except OSError:
            return ""
        target = text[5:].strip() if text.startswith("ref: ") else ""
        return target if _ref_name(target) else ""

    def remotes(self):
        """The repository's remotes, as its own config names them: origin first."""
        path = os.path.join(self.gitdir, "config")
        st = _stat(path)
        if st != self._config[0]:
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read(gitio.MAX_CONFIG_BYTES)
            except OSError:
                text = ""
            names = {m.group(1) for m in _REMOTE.finditer(text) if _ref_name("refs/remotes/" + m.group(1) + "/x")}
            self._config = (st, tuple(sorted(names, key=lambda n: (n != "origin", n))))
        return self._config[1]

    def _packed_refs(self):
        path = os.path.join(self.gitdir, "packed-refs")
        st = _stat(path)
        if st == self._packed[0]:
            return self._packed[1]
        refs = {}
        if st is not None:
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError:
                return self._packed[1]                  # as last read
            for line in data.decode("utf-8", "replace").split("\n"):
                oid, _, name = line.rstrip("\r").partition(" ")
                if _OID.match(oid) and name.startswith(("refs/heads/", "refs/remotes/", "refs/orch/")):
                    refs[name] = oid
        self._packed = (st, refs)
        return refs

    def _listing(self):
        st = _stat(os.path.join(self.gitdir, "reftable", "tables.list"))
        if st != self._listed[0]:
            rc, out = self._run(["for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)",
                                 "refs/heads/", "refs/remotes/", "refs/orch/"], self.gitdir)
            if rc != 0:
                return None
            values, targets = {}, {}
            for line in out.splitlines():
                parts = line.split("\0")
                if len(parts) == 3:
                    if _OID.match(parts[1]):
                        values[parts[0]] = parts[1]
                    if parts[2]:
                        targets[parts[0]] = parts[2]
            self._listed = (st, values, targets)
        return self._listed[1], self._listed[2]


def default_commits(gitdir, run):
    """The commits the default branch is at, as the ref files of the git folder `gitdir` name them
    (read without git but in a reftable repository, where `run(args, cwd)` lists them): main and
    master here, and each remote's HEAD, main and master, under refs/remotes and, in a shadow
    repository, refs/orch."""
    refs = _Refs(gitdir, run)
    remotes = set(refs.remotes())
    for root in ("refs/remotes", "refs/orch"):
        try:
            remotes.update(n for n in os.listdir(os.path.join(gitdir, *root.split("/"))) if _ref_name(f"{root}/{n}/x"))
        except OSError:
            pass
    remotes.update(name.split("/")[2] for name in refs._packed_refs() if name.count("/") >= 3
                   and name.startswith(("refs/remotes/", "refs/orch/")))
    names = [f"refs/heads/{b}" for b in DEFAULT_NAMES] + [f"{root}/{r}/{b}" for root in ("refs/remotes", "refs/orch")
                                                          for r in sorted(remotes) for b in ("HEAD",) + DEFAULT_NAMES]
    return sorted({v for v in (refs.value(n) for n in names) if v})


def default_names(gitdir, run):
    """The names the default branch goes by in the git folder `gitdir`: the one a remote's HEAD
    names, and DEFAULT_NAMES."""
    found = default_branch(_Refs(gitdir, run))
    return {name for name in (found,) + DEFAULT_NAMES if name}


def default_branch(refs):
    """The default branch's name: the one a remote's HEAD names (origin's first), else the first of
    DEFAULT_NAMES that is a branch here or a remote's; "" when there is none."""
    remotes = refs.remotes()
    for name in remotes:
        prefix = f"refs/remotes/{name}/"
        target = refs.symref(prefix + "HEAD")
        if target.startswith(prefix) and target != prefix + "HEAD":
            return target[len(prefix):]
    for branch in DEFAULT_NAMES:
        if refs.value("refs/heads/" + branch) or any(refs.value(f"refs/remotes/{r}/{branch}") for r in remotes):
            return branch
    return ""


# ------------------------------------------------------------------------------- git
class _Git:
    """git commands in one git folder, counted; with `scratch`, the objects they write (a trial
    merge's trees) go there and the folder's own are read through it."""

    def __init__(self, gitdir, watch, scratch=None):
        self.path, self.watch, self.scratch = gitdir, watch, scratch

    def git(self, args, raw=False, env=None, data=None):
        self.watch.git_calls += 1
        argv, full = git_command(list(args), self.path)
        argv[1:1] = gitio.NO_HOOKS
        for name in gitio.INHERITED:
            full.pop(name, None)
        full.update(GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
        if self.scratch:
            objects = os.path.join(self.scratch, "objects")
            for part in ("info", "pack"):                   # git takes an object store only once it exists
                os.makedirs(os.path.join(objects, part), exist_ok=True)
            full.update(GIT_OBJECT_DIRECTORY=objects,
                        GIT_ALTERNATE_OBJECT_DIRECTORIES=os.path.join(self.path, "objects"))
        full.update(env or {})
        stdin = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
        try:
            proc = subprocess.run(argv, cwd=self.path, env=full, capture_output=True, timeout=gitio.TIMEOUT,
                                  creationflags=_NO_WINDOW, **stdin)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise gitio.GitError(f"git {args[0]}: {type(exc).__name__}") from None
        check_ownership(proc.returncode, proc.stderr.decode("utf-8", "replace"), self.path)
        return proc.returncode, proc.stdout if raw else proc.stdout.decode("utf-8", "replace")


class _Counted:
    """A shadow repository's git, counted."""

    def __init__(self, shadow, watch):
        self.shadow, self.path, self.watch = shadow, shadow.path, watch

    def git(self, args, raw=False, env=None, data=None):
        self.watch.git_calls += 1
        return self.shadow.git(args, raw=raw, env=env, data=data)


def _ancestry(git, tip, refs):
    """{commit: [parents]} of the commits on a path from `tip` to any of `refs`, from one git call."""
    rc, out = git.git(["rev-list", "--parents", "--ancestry-path", "^" + tip] + sorted(refs) + ["--"])
    if rc != 0:
        raise gitio.GitError(f"git rev-list --ancestry-path exited {rc}")
    parents = {}
    for line in out.splitlines():
        parts = line.split()
        if parts:
            parents[parts[0]] = parts[1:]
    return parents


def _how(parents, start, tip):
    """fast-forward when the first parents from `start` lead back to `tip`, else merge: the commit
    where they leave the path took the tip in through another parent."""
    commit = start
    for _ in range(len(parents) + 1):
        if commit == tip:
            return "fast-forward"
        first = (parents.get(commit) or [""])[0]
        if first == tip:
            return "fast-forward"
        if first not in parents:
            return "merge"
        commit = first
    return "unknown"


def _holder(defaults, tip, parents):
    """The first (short name, commit) of `defaults` that holds `tip`, by `parents` from _ancestry."""
    return next(((short, v) for short, v in defaults if v == tip or v in parents), None)


def copied(git, tip, default, patch_ids):
    """How the default branch holds a tip that is not its ancestor: rebase, squash or unknown, or
    "" when it does not hold the branch's changes."""
    rc, out = git.git(["merge-base", tip, default])
    fork = out.strip() if rc == 0 else ""
    if not fork or fork == tip:
        return ""
    if not ladder.coverage(git, tip, default, fork, patch_ids).how:
        return ""
    history = patch_ids.since(git, default, fork)
    mine = [p for p in (ladder._patches(git, ["--first-parent", f"{fork}..{tip}"]) or {}).values() if p]
    if len(mine) >= 2 and all(p in history for p in mine):
        return "rebase"
    whole = ladder._whole_patch(git, fork, tip)
    if whole and whole in history or len(mine) == 1 and mine[0] in history:
        return "squash"
    return "unknown"


# ------------------------------------------------------------------------------- following them
class _Branch:
    """One session's branch, as followed."""
    __slots__ = ("sid", "branch", "agent", "repo_id", "base", "reset", "after", "started", "live", "ended", "ready",
                 "off", "tip", "stamp", "asked", "tried", "looked", "retry")

    def __init__(self, sid, branch, ready):
        self.sid, self.branch = sid, branch
        self.agent, self.repo_id, self.base, self.started = "", None, "", 0
        self.reset = ""                     # a commit the default branch held that the branch was moved back onto
        self.after = False                  # a plain-git session after another on its branch: its tip is not its own
        self.live, self.ended = False, None
        self.ready = ready                  # (ts, commit) once ready
        self.off = False                    # not followed for now: not watched, or the default branch itself
        self.tip = ""                       # its tip, as last read
        self.stamp = None                   # the stats of the ref files its answer depends on, as last looked at
        self.asked = None                   # (tip, its remote-tracking branches, the default branch) last asked of git
        self.tried = frozenset()            # the default branch's commits a squash or a rebase merge was looked for in
        self.looked = 0.0                   # when it was last looked at (monotonic): the longest wait goes first
        self.retry = 0.0                    # after a failed look: when to look again (monotonic)

    def follow(self, session):
        self.agent, self.repo_id = session["agent"], session.get("repo_id")
        self.base, self.started = session.get("base_commit") or "", session.get("started") or 0
        self.live, self.ended = True, None


class _Where:
    """Where a branch's refs are: the git folder's refs and git, its tip's ref, its remote-tracking
    branches, the default branch's refs (the remote ones first) with their short names, and the
    stats every answer there depends on."""
    __slots__ = ("kind", "refs", "git", "trial", "tip", "tracking", "defaults", "shared")

    def __init__(self, kind, refs=None, git=None, trial=None, tip="", tracking=(), defaults=(), shared=()):
        self.kind, self.refs, self.git, self.trial = kind, refs, git, trial
        self.tip, self.tracking, self.defaults, self.shared = tip, tracking, defaults, shared


class Watch:
    """The coordinator's watch on every session's branch: records, once each, when it was ready
    and when it was merged. `step` runs at every pass and does its work on the level-0 timer."""

    def __init__(self, state, record, log, now):
        self.state, self.record, self.log = state, record, log
        self.git_calls = 0                  # git commands run (the budget's tests read it)
        self.looks = 0                      # branches looked at
        self._branches = {}                 # (session id, branch) -> _Branch
        self._ready_at = {}                 # (session id, branch) -> (ts, commit) of its branch_ready
        self._done = set()                  # (session id, branch) merged: never looked at again
        self._newly = []                    # the sessions whose branch was found merged, not yet asked for
        self._queue = set()                 # (session id, branch) to look at
        self._refs = {}                     # git folder -> _Refs
        self._ids = {}                      # git folder -> ladder.PatchIds
        self._repos = {}                    # repository id -> common_dir
        self._defaults = {}                 # git folder -> (stats, default branch, its refs)
        self._pass = {}                     # common_dir -> what this pass found of it
        self._scratch = os.path.join(state.root, FOLDER)
        self._drop_scratch()                # what an interrupted pass left
        horizon = now - FOLLOW_DAYS * 86400 * NS
        for key, kinds in recorded(record).items():
            if READY in kinds:
                ts, d = kinds[READY]
                self._ready_at[key] = (ts, d.get("commit") or "")
            if MERGED in kinds:
                self._done.add(key)
        for s in record.sessions(states=("live",)):     # the coordinator's sessions: the ones that ended while
            self._follow(s)                             # no coordinator ran end at its first pass
        for key, ready in self._ready_at.items():
            if key in self._done or key in self._branches or ready[0] < horizon:
                continue
            s = record.session(key[0])
            if s is not None and s["state"] != "live":
                b = self._branches[key] = _Branch(key[0], key[1], ready)
                b.follow(s)
                b.live, b.ended = False, s["last_seen"]
                if s["branch"] != key[1]:
                    b.base = ""                         # the session went on to another branch: its base is that one's
                self._queue.add(key)

    def merged(self, sid, branch):
        """Whether the record has session `sid`'s branch `branch` merged into the default branch."""
        return (sid, branch) in self._done

    def take_merged(self):
        """The sessions whose branch was found merged since this was last asked, each once."""
        out, self._newly = self._newly, []
        return out

    def step(self, live, cfg, now, due=True):
        """One pass: follow `live` (the coordinator's live sessions, by id); when `due` (the
        level-0 timer), look at the branches whose ref files moved, within the budget. What a
        look finds first is recorded at once."""
        self._sessions(live, now)
        if not due and not self._queue:
            return
        self._pass = {}
        try:
            if due:
                self._moved(cfg, now)
            self._look_at_queue(cfg, now)
        finally:
            self._drop_scratch()

    # the sessions
    def _follow(self, s):
        """Follow a live session's branch; returns its key, or None when it has none."""
        branch = s.get("branch") or ""
        if not branch or s.get("repo_id") is None:
            return None
        key = (s["id"], branch)
        if key in self._done:
            return key
        b = self._branches.get(key)
        if b is None:
            b = self._branches[key] = _Branch(s["id"], branch, self._ready_at.get(key))
            b.after = s["agent"] == sessionkinds.LEVEL0 and any(
                o.sid != s["id"] and o.repo_id == s.get("repo_id") and o.branch == branch
                for o in self._branches.values())
            self._queue.add(key)
        elif not b.live:
            self._queue.add(key)                        # back again
        b.follow(s)
        return key

    def _sessions(self, live, now):
        on = {self._follow(s) for s in live.values() if s.get("state") == "live"}
        for key, b in self._branches.items():
            if b.live and key not in on:                # ended, or gone on to another branch or worktree
                row = self.record.session(b.sid)
                b.live, b.ended = False, (row["last_seen"] if row is not None else now)
                self._queue.add(key)                    # its end can make it ready

    def _moved(self, cfg, now):
        horizon = now - FOLLOW_DAYS * 86400 * NS
        for key, b in list(self._branches.items()):
            if not b.live and b.ready is not None and b.ready[0] < horizon:
                self._drop(key)
                continue
            where = self._where(b, cfg)
            if where is None:
                self._off(key, b)
            elif b.off or b.retry:
                if time.monotonic() >= b.retry:
                    self._queue.add(key)
            elif where.kind != _TEAM and self._stamp(b, where) != b.stamp:
                self._queue.add(key)

    def _look_at_queue(self, cfg, now):
        start, done = time.monotonic(), 0
        for key in sorted(self._queue, key=lambda k: (self._branches[k].looked if k in self._branches else 0.0, k)):
            if done >= MIN_PER_PASS and time.monotonic() - start >= BUDGET_SECONDS:
                break                                   # the rest wait for the next pass, as they were
            self._queue.discard(key)
            b = self._branches.get(key)
            if b is None:
                continue
            done += 1
            self.looks += 1
            b.looked = time.monotonic()
            self._look(key, b, cfg, now)

    # where its refs are
    def _common_dir(self, repo_id):
        if repo_id not in self._repos:
            self._repos = {r["id"]: r["common_dir"] for r in self.record.repos()}
        return self._repos.get(repo_id)

    def _refs_of(self, gitdir):
        refs = self._refs.get(gitdir)
        if refs is None:
            refs = self._refs[gitdir] = _Refs(gitdir, lambda args, cwd: _Git(cwd, self).git(args))
        return refs

    def _where(self, b, cfg):
        """Where b's refs are, or None when it is not followed for now: its repository is not
        watched, or it is the default branch, or another remote's branch."""
        common_dir = self._common_dir(b.repo_id)
        if not common_dir or not config.is_watched(cfg, common_dir):
            return None
        if b.agent == _TEAM:
            return _Where(_TEAM)
        if b.agent == _CLOUD:
            name = remote.settings(cfg, common_dir)["remote"]
            ref = f"{remote.REF_ROOT}/{b.branch}"
            if not b.branch.startswith(name + "/") or not _ref_name(ref):
                return None
            shadow = remote.Shadow(self.state, common_dir)
            refs, git = self._refs_of(shadow.path), _Counted(shadow, self)
            head = f"{remote.REF_ROOT}/{name}/HEAD"
            return _Where(_CLOUD, refs, git, git, ref, (), ((head, name + "/HEAD"),),
                          refs.shared() + (refs.stat(head),))
        refs = self._refs_of(common_dir)
        known = self._pass.get(common_dir)
        if known is None:
            known = self._pass[common_dir] = self._repo(refs)
        shared, default, defaults, remotes = known
        if b.branch == default or not _ref_name("refs/heads/" + b.branch):
            return None
        return _Where(_LOCAL, refs, _Git(common_dir, self), _Git(common_dir, self, self._scratch),
                      "refs/heads/" + b.branch, tuple(f"refs/remotes/{r}/{b.branch}" for r in remotes), defaults,
                      shared)

    def _repo(self, refs):
        """(the stats of the files the default branch is read from, its name, its refs (the remote
        ones first) with their short names, the remotes) of one repository: once a pass."""
        remotes = refs.remotes()
        prefixes = ["refs/heads/"] + [f"refs/remotes/{r}/" for r in remotes]
        candidates = [f"refs/remotes/{r}/HEAD" for r in remotes] + [p + n for n in DEFAULT_NAMES for p in prefixes]
        base = refs.shared() + tuple(refs.stat(c) for c in candidates)
        known = self._defaults.get(refs.gitdir)
        if known is None or known[0] != base:
            name, defaults = default_branch(refs), ()
            if name:
                defaults = tuple((f"refs/remotes/{r}/{name}", f"{r}/{name}") for r in remotes) + (
                    (f"refs/heads/{name}", name),)
            known = self._defaults[refs.gitdir] = (base, name, defaults)
        _, name, defaults = known
        return base + tuple(refs.stat(ref) for ref, _ in defaults), name, defaults, remotes

    def _stamps(self, where):
        """(the stats a branch's answer depends on, those of its remote-tracking branches)."""
        return (where.shared + (where.refs.stat(where.tip),), tuple(where.refs.stat(t) for t in where.tracking))

    def _stamp(self, b, where):
        own, tracking = self._stamps(where)
        return own + (tracking if b.ready is None else ())

    # a look
    def _look(self, key, b, cfg, now):
        where = self._where(b, cfg)
        if where is None:
            self._off(key, b)
            return
        b.off, b.retry, asked = False, 0.0, b.asked
        try:
            if where.kind == _TEAM:
                self._look_at_team(key, b, now)
                return
            own, tracking = self._stamps(where)         # before the values: a ref that moves now is seen next time
            settled = self._answer(key, b, where, now)
        except (sqlite3.Error, MemoryError):
            raise                                       # the record's own failure: the coordinator's to handle
        except (gitio.GitError, gitio.UntrustedRepositoryError, remote.ShadowBroken, OSError) as exc:
            self.log.warning("branch %s of session %s not looked at: %s", b.branch, b.sid, exc)
            b.asked, b.retry = asked, time.monotonic() + RETRY_SECONDS
            return
        if settled and key in self._branches:
            b.stamp = own + (tracking if b.ready is None else ())

    def _answer(self, key, b, where, now):
        """Look at a branch's refs and record what is seen first; asks git only when one of them
        moved since it last did. False when one cannot be read just now."""
        refs = where.refs
        tip = refs.value(where.tip)
        if tip is None:
            return False
        b.tip = tip
        if b.after and tip:                             # what is there is the other session's
            b.reset, b.after = tip, False
        if not tip or tip in (b.base, b.reset):         # gone, or no commit of its own (yet)
            if not b.live:
                self._drop(key)                         # deleted, or ended with nothing of its own: stays as it is
            b.asked = None                              # what it had is no longer its work
            return True
        if b.ready is None and where.kind == _CLOUD:
            self._mark_ready(key, b, b.started or now, "seen", tip)
        elif b.ready is None and not b.live:
            self._mark_ready(key, b, b.ended or now, "ended", tip)
        tracking = tuple(refs.value(t) for t in where.tracking) if b.ready is None else ()
        defaults = tuple((short, refs.value(ref)) for ref, short in where.defaults)
        if None in tracking or any(v is None for _, v in defaults):
            return False
        defaults = tuple((short, v) for short, v in defaults if v)
        asked, b.asked = b.asked, (tip, tracking, defaults)
        if b.asked == asked:
            return True
        others = {v for v in tracking + tuple(v for _, v in defaults) if v and v != tip}
        parents = _ancestry(where.git, tip, others) if others else {}
        if asked is not None and asked[0] != tip and _holder(defaults, tip, parents) \
                and self._moved_onto_default(key, b, where, asked[0], tip, defaults, now):
            return True
        if b.ready is None and any(v == tip or v in parents for v in tracking if v):
            self._mark_ready(key, b, now, "pushed", tip)
        moved = [(short, v) for short, v in defaults if v not in b.tried]  # a squash or a rebase: where it moved
        b.tried = frozenset(v for _, v in defaults)
        how, into = self._merge_of(where, tip, defaults, moved, parents)
        if how:
            self._mark_merged(key, b, now, how, tip, into)
        return True

    def _moved_onto_default(self, key, b, where, old, tip, defaults, now):
        """The tip moved onto a commit the default branch holds. Grown from `old`, its work as last
        seen, through first parents: the default branch took the branch in (False: the tip says
        how). Else the branch was rebased or reset onto the default branch: merged when `old` is
        on it, else moved back there with none of its own, which is no merge."""
        others = {v for _, v in defaults if v != old}
        parents = _ancestry(where.git, old, others) if others else {}
        if tip in parents and _how(parents, tip, old) == "fast-forward":
            return False
        b.tried = frozenset(v for _, v in defaults)
        how, into = self._merge_of(where, old, defaults, defaults, parents)
        if how:
            self._mark_merged(key, b, now, how, old, into)
        else:
            b.reset = tip
        return True

    def _merge_of(self, where, tip, defaults, moved, parents):
        """(how, the short name of the default branch's ref that holds `tip`), ("", "") for none:
        as an ancestor (`parents` from _ancestry), else copied, looked for in `moved` alone."""
        into = _holder(defaults, tip, parents)
        if into is not None:
            return _how(parents, into[1], tip), into[0]
        ids, tried = self._ids.setdefault(where.git.path, ladder.PatchIds()), set()
        for short, v in moved:
            if v not in tried:
                tried.add(v)
                how = copied(where.trial, tip, v, ids)
                if how:
                    return how, short
        return "", ""

    def _look_at_team(self, key, b, now):
        """A teammate's branch: ready when first seen. The team code works out whether it is
        merged and ends its session then; how, it is worked out here, in the shadow."""
        row = self.record.team_session(b.sid)
        tip = row["tip"] if row is not None else ""
        if not tip or tip == b.base:
            if not b.live:
                self._drop(key)
            return
        if b.ready is None:
            self._mark_ready(key, b, b.started or now, "seen", tip)
        if b.live:
            return
        if not row["merged"]:
            self._drop(key)                             # gone, stale or no longer named: stays as it is
            return
        shadow = remote.Shadow(self.state, self._common_dir(b.repo_id))
        git, how = _Counted(shadow, self), "unknown"
        default = self._refs_of(shadow.path).value(f"{remote.REF_ROOT}/{row['remote']}/HEAD")
        if default:
            parents = _ancestry(git, tip, {default}) if default != tip else {}
            if default == tip or default in parents:
                how = _how(parents, default, tip)
            else:
                how = copied(git, tip, default, self._ids.setdefault(shadow.path, ladder.PatchIds())) or "unknown"
        self._mark_merged(key, b, now, how, tip, row["remote"] + "/HEAD")

    # what is recorded
    def _record(self, b, ts, kind, data):
        text = json.dumps(dict(data, branch=b.branch), sort_keys=True, separators=(",", ":"))
        with self.record.transaction():
            self.record.db.execute("INSERT INTO changes (ts, kind, session_id, finding_key, ref) "
                                   "VALUES (?, ?, ?, ?, NULL)", (int(ts), kind, b.sid, text))

    def _mark_ready(self, key, b, ts, how, tip):
        self._record(b, ts, READY, {"commit": tip, "how": how})
        b.ready = self._ready_at[key] = (ts, tip)
        self.log.info("branch %s of session %s ready (%s)", b.branch, b.sid, how)

    def _mark_merged(self, key, b, ts, how, tip, into):
        if b.ready is None:
            self._mark_ready(key, b, ts, "merged", tip)
        self._record(b, ts, MERGED, {"commit": tip, "how": how, "into": into})
        self.log.info("branch %s of session %s merged into %s (%s)", b.branch, b.sid, into, how)
        self._done.add(key)
        self._newly.append(b.sid)
        self._drop(key)

    def _off(self, key, b):
        """Not followed for now: a live session's branch waits, an ended one's is let go."""
        if b.live:
            b.off = True
        else:
            self._drop(key)

    def _drop(self, key):
        self._branches.pop(key, None)
        self._queue.discard(key)

    def _drop_scratch(self):
        if os.path.isdir(self._scratch):
            try:
                gitio.remove_tree(self._scratch)
            except OSError as exc:
                self.log.warning("the trial merges' scratch store %s not removed: %s", self._scratch, exc)
