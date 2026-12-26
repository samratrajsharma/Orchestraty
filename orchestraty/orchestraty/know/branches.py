"""Open branches: what sessions changed that is not on the default branch yet, branch by branch,
with the facts about each: its tip and base, its changes and their contracts, the places that
call what it changes and the tests among them, the findings it shares, its size, and how it
stacks on other open branches.

An open branch is a session's branch whose work is not on the default branch yet:

* a branch the sessions here work on (Claude Code, Codex, Antigravity, plain git), live or ended:
  refs/heads/<branch> of the repository;
* a cloud agent's branch (a session of agent cloud), at its tip as the shadow repository last
  fetched it;
* a teammate's branch (a session of agent team), at its tip as team sync last saw it.

The default branch is what the repository and the shadow know of it: the remote's default as this
clone has it (refs/remotes/origin/HEAD, else origin/main or origin/master), the local branch of that
name (else main or master), and the remote's default as the shadow last fetched it. A branch is no
longer open once one of these holds its tip, or once merging it into one would leave that one as it
is (a squash or rebase merge, found by a trial merge). A teammate's branch is merged when team
sync's test says so (team/merged.py, from the branch's fork).

Nothing is written to the repository, the record or the shadow. Their refs are read where they
are, and so is the code at a base commit the repository has: the engine's index of it, through
the parse cache in the state folder, as the live map reads it. Every other git command (the
walks, the trial merges, the diffs) runs in a scratch bare repository in the state folder
(``<state>/branches/read-*``), which reads the repository's objects and the shadow's through
objects/info/alternates, so the trees a trial merge makes land there, and no program the
repository's own config names (a filter, a merge driver) and none of its hooks can run. The
scratch repository is removed when the answer is made; one an interrupted run left is removed by
the next run after an hour. What comes out is paths, symbols, contracts, rule ids, sessions,
agents, branches, commit ids, line counts and times.
"""
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager

from orch_engine.check import is_test_path
from orch_engine.config import Config
from orch_engine.ingest import git_command

from orchestraty import gitio, mergeorder, remote, sessionkinds
from orchestraty.coordinator.record import Record, repo_name
from orchestraty.livemap import index as live_index
from orchestraty.livemap import map as livemap
from orchestraty.team import merged as merged_ladder

LOCAL, CLOUD, TEAM = "local", sessionkinds.CLOUD, sessionkinds.TEAM
MAX_OWN = 1000                 # the newest commits of a branch read to tell how branches stack
SEVERITY = {"none": 0, "compatible": 1, "review": 2, "breaking": 3}
FUNCTIONS = ("function", "method")
USES = ("calls", "inherits")
SCRATCH = "branches"           # <state>/branches: the scratch repositories of the runs going on
STALE_SECONDS = 3600           # a scratch repository older than this is an interrupted run's


def is_test_file(path):
    """Whether a repository path is a test file: by its name (test_*.py, *_test.py, conftest.py,
    tests.py, *.test.js, *.spec.ts and the like) or by a folder named tests, test or __tests__."""
    return is_test_path(path)


def open_branches(state, common_dir, places=False, callers=True):
    """Which branches of the repository whose git folder is `common_dir` hold work that is not on
    its default branch yet, and what are the facts about each? With `places`, each changed symbol
    also names its callers and the test files among them; without `callers`, the code at the bases
    is not indexed: no symbol has a type, callers or tests, and nothing is untested.

    Returns {"repository": {"name", "common_dir"}, "defaults": [{"name", "commit"}], "branches":
    [branch], "unread": [{"name", "why"}]}; "unread" names the branches whose tip could not be
    read. Each branch, by name:

    * key: "local:<branch>" for a branch here, the session id for a cloud agent's or a teammate's;
      kind: "local", "cloud" or "team"; name: as merge order names it; branch: as the record has it;
    * sessions, agents, live: the sessions that worked on it, their agents, whether one is live;
    * tip, base: its tip, and the commit its work starts from: where it leaves the default branch,
      or, when it is stacked, the newest commit it shares with its parent;
    * last_change: its tip's commit time (seconds);
    * files ({path: status}) and symbols: what the record has of its sessions' changes, kept to
      the files that differ from base to tip. Each symbol: symbol, kind, contract, reasons, file,
      moved_from, type ("function", "method", "class" or ""), callers (the places in the
      repository at its base that call it, or inherit it) and tests (those of them in test files;
      for a branch that changes test files, counted in its own copy of the code);
      With `places`: used_by (those places' functions and classes, as path::name) and test_files
      (the test files among them, or among the branch's own copy's when it changes test files);
    * untested: the changed functions and methods that no test calls (a removed one is never in it);
    * shared: the open findings it shares with other open branches, as {"key", "rule", "strength",
      "symbol", "file", "with": [their keys]};
    * size: {"files", "added", "removed"}, files and lines from base to tip (for a teammate's branch,
      the part not on the default branch yet);
    * parent, children: the key of the open branch it is based on ("" for none), and those of the
      open branches based on it;
    * unread: what could not be read of it (["..."], empty when everything was).
    """
    common_dir = os.path.normpath(common_dir)
    out = {"repository": {"name": repo_name(common_dir), "common_dir": common_dir}, "defaults": [],
           "branches": [], "unread": []}
    if not os.path.exists(state.record):
        return out
    record = Record(state.record, readonly=True)
    try:
        repo_id = record.known_repo(common_dir)
        if repo_id is not None:
            shadow = remote.Shadow(state, common_dir)
            far = shadow.path if shadow.exists() else None
            with _scratch(state, [common_dir] + ([far] if far else [])) as reader:
                _Work(state, record, repo_id, common_dir, far, reader, places, callers).run(out)
        return out
    finally:
        record.close()


@contextmanager
def _scratch(state, sources):
    """A bare repository in the state folder that reads the objects of the git folders `sources`
    (the repository's, the shadow's) through objects/info/alternates; removed after."""
    folder = os.path.join(state.root, SCRATCH)
    os.makedirs(folder, exist_ok=True)
    for name in os.listdir(folder):
        old = os.path.join(folder, name)
        try:
            if name.startswith("read-") and time.time() - os.stat(old).st_mtime > STALE_SECONDS:
                gitio.remove_tree(old)
        except OSError:
            pass                                  # in use, or gone already: the next run tries again
    path = tempfile.mkdtemp(prefix="read-", dir=folder)
    try:
        gitio.run(["init", "--bare", "--quiet", "--template=", path], folder)
        alternates = os.path.join(path, "objects", "info", "alternates")
        os.makedirs(os.path.dirname(alternates), exist_ok=True)
        with open(alternates, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("".join(os.path.join(s, "objects").replace("\\", "/") + "\n" for s in sources))
        yield _Reader(path)
    finally:
        try:
            gitio.remove_tree(path)
        except OSError:
            pass


class _Reader:
    """git in one repository (a scratch one, or where refs are read), with the environment
    cleared of what would point it elsewhere."""

    def __init__(self, path):
        self.path = path

    def git(self, args, raw=False, env=None, data=None):
        """(return code, stdout) of one git command; stdout is bytes when `raw`, `data` its input."""
        argv, full = git_command(list(args), self.path)
        for name in gitio.INHERITED:
            full.pop(name, None)
        full.update(GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
        full.update(env or {})
        stdin = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
        try:
            proc = subprocess.run(argv, cwd=self.path, env=full, capture_output=True, timeout=gitio.TIMEOUT, **stdin)
        except (OSError, subprocess.SubprocessError):
            return 1, b"" if raw else ""
        return proc.returncode, proc.stdout if raw else proc.stdout.decode("utf-8", "replace")

    def present(self, commits):
        """The ones of `commits` this repository has, as commits."""
        commits = sorted(set(c for c in commits if c))
        if not commits:
            return set()
        rc, text = self.git(["cat-file", "--batch-check"], data=("\n".join(commits) + "\n").encode("ascii"))
        return {p[0] for p in (line.split() for line in text.splitlines()) if rc == 0 and len(p) == 3
                and p[1] == "commit"}

    def times(self, commits):
        """{commit: its commit time in seconds}."""
        commits = sorted(set(c for c in commits if c))
        if not commits:
            return {}
        rc, text = self.git(["log", "--no-walk=unsorted", "--format=%H %ct"] + commits)
        return {p[0]: int(p[1]) for p in (line.split() for line in text.splitlines())
                if rc == 0 and len(p) == 2 and p[1].isdigit()}


class _Branch:
    """One candidate branch while its facts are worked out."""

    def __init__(self, key, kind, branch, sessions, tip, recorded="", team=None):
        self.key, self.kind, self.branch, self.sessions, self.tip = key, kind, branch, sessions, tip
        self.recorded, self.team = recorded, team
        self.own, self.fork, self.base, self.view, self.parent, self.children = None, "", "", ("", ""), "", []
        self.paths, self.size, self.unread = None, {"files": 0, "added": 0, "removed": 0}, []


class _Work:
    """The facts of one repository's open branches, read once."""

    def __init__(self, state, record, repo_id, common_dir, far, reader, places=False, callers=True):
        self.state, self.record, self.repo_id, self.common_dir = state, record, repo_id, common_dir
        self.places, self.callers = places, callers
        self.here = _Reader(common_dir)                       # its refs, and which commits it has
        self.far = _Reader(far) if far else None              # the shadow's refs
        self.reader = reader                                  # every other command: the scratch repository
        self.defaults = []
        self.patch_ids = merged_ladder.PatchIds()
        self.top = os.path.dirname(common_dir) if os.path.basename(common_dir) == ".git" else common_dir

    def run(self, out):
        sessions = self.record.sessions(repo_id=self.repo_id)
        team_rows = {r["session_id"]: r for r in self.record.team_sessions(self.repo_id)}
        heads, mine = self._refs_here()
        fetched, theirs = self._refs_fetched()
        out["defaults"] = [{"name": n, "commit": c} for n, c in mine] + [
            {"name": f"{r}/HEAD", "commit": c} for r, c in sorted(theirs.items())]
        self.defaults = sorted({c for _, c in mine} | set(theirs.values()))
        candidates = self._candidates(sessions, team_rows, heads, mine, fetched)
        self._walk(candidates)
        out["unread"] += [{"name": self._name(b), "why": "its tip cannot be read"} for b in candidates if b.own is None]
        branches = [b for b in candidates if b.own]
        merged = self._merged(branches, theirs)
        branches = [b for b in branches if b.key not in merged]
        self._stack(branches)
        self._sizes(branches)
        times = self.reader.times(b.tip for b in branches)
        facts = {b.key: self._changes(b) for b in branches}
        if self.callers:
            self._callers(branches, facts)
        shared = self._shared(branches)
        for b in sorted(branches, key=lambda b: (self._name(b), b.key)):
            files, symbols = facts[b.key]
            untested = sorted(s["symbol"] for s in symbols if self.callers
                              and s["type"] in FUNCTIONS and s["kind"] != "removed" and not s["tests"])
            out["branches"].append({
                "key": b.key, "kind": b.kind, "name": self._name(b), "branch": b.branch,
                "sessions": [s["id"] for s in b.sessions], "agents": self._agents(b),
                "live": any(s["state"] == "live" for s in b.sessions), "tip": b.tip, "base": b.base,
                "last_change": times.get(b.tip, 0), "files": files, "symbols": symbols, "untested": untested,
                "shared": shared.get(b.key, []), "size": b.size, "parent": b.parent,
                "children": sorted(b.children), "unread": b.unread})
        return out

    # ------------------------------------------------------------------ refs and candidates
    def _refs_here(self):
        """({branch: tip} of the repository's own branches, [(name, commit)] of its default branch:
        the remote's default as this clone has it, then the local branch of that name)."""
        rc, text = self.here.git(["for-each-ref", "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)",
                                  "refs/heads", "refs/remotes"])
        heads, tracked, pointed = {}, {}, {}
        for line in text.splitlines() if rc == 0 else ():
            parts = line.split("\0")
            if len(parts) != 4:
                continue
            ref, oid, kind, target = parts
            if ref.startswith("refs/heads/") and kind == "commit":
                heads[ref[len("refs/heads/"):]] = oid
            elif ref.startswith("refs/remotes/") and ref.endswith("/HEAD"):
                if target.startswith("refs/remotes/"):
                    pointed[ref[len("refs/remotes/"):-len("/HEAD")]] = target[len("refs/remotes/"):]
            elif ref.startswith("refs/remotes/") and kind == "commit":
                tracked[ref[len("refs/remotes/"):]] = oid
        order = (["origin"] if "origin" in pointed else []) + sorted(pointed)
        chosen = next((pointed[r] for r in order if pointed[r] in tracked), None)
        chosen = chosen or next((n for n in ("origin/main", "origin/master") if n in tracked), None)
        defaults = [(chosen, tracked[chosen])] if chosen else []
        local = chosen.split("/", 1)[1] if chosen and "/" in chosen else None
        local = local if local in heads else next((n for n in ("main", "master") if n in heads), None)
        if local:
            defaults.append((local, heads[local]))
        return heads, defaults

    def _refs_fetched(self):
        """({remote: {branch: tip}} of the cloud branches the shadow fetched, {remote: its default's tip})."""
        if self.far is None:
            return {}, {}
        rc, text = self.far.git(["for-each-ref", "--format=%(refname)%00%(objectname)%00%(objecttype)",
                                 remote.REF_ROOT + "/"])
        fetched, defaults = {}, {}
        prefix = remote.REF_ROOT + "/"
        for line in text.splitlines() if rc == 0 else ():
            parts = line.split("\0")
            if len(parts) != 3 or parts[2] != "commit" or not parts[0].startswith(prefix):
                continue
            name, _, branch = parts[0][len(prefix):].partition("/")
            if branch == "HEAD":
                defaults[name] = parts[1]
            elif branch:
                fetched.setdefault(name, {})[branch] = parts[1]
        return fetched, defaults

    def _candidates(self, sessions, team_rows, heads, mine, fetched):
        """The branches that may be open: every branch of the sessions here that still exists and
        is not the default branch itself, and the live cloud and team sessions' branches."""
        skip = {n for n, _ in mine} | {n.split("/", 1)[1] for n, _ in mine if "/" in n}
        groups = {}
        for s in sessions:
            if s["agent"] not in sessionkinds.REMOTE and s.get("branch") and s["branch"] not in ("HEAD",) + tuple(skip):
                groups.setdefault(s["branch"], []).append(s)
        out = []
        for branch, group in sorted(groups.items()):
            if branch in heads:
                bases = [s["base_commit"] for s in group if s.get("base_commit")
                         and not str(s["base_commit"]).startswith("snap:")]
                out.append(_Branch("local:" + branch, LOCAL, branch, group, heads[branch],
                                   recorded=bases[0] if bases else ""))
        for s in sessions if self.far is not None else ():
            if s["agent"] == CLOUD and s["state"] == "live":
                name, _, branch = str(s.get("branch") or "").partition("/")
                tip = fetched.get(name, {}).get(branch)
                if tip:
                    out.append(_Branch(s["id"], CLOUD, s["branch"], [s], tip))
            elif s["agent"] == TEAM and s["state"] == "live":
                row = team_rows.get(s["id"])
                if row and row.get("tip") and not row.get("merged"):
                    out.append(_Branch(s["id"], TEAM, s["branch"], [s], row["tip"], recorded=s.get("base_commit") or "",
                                       team=row))
        return out

    def _walk(self, candidates):
        """Each candidate's own commits (b.own: those no default branch holds, newest first; None when
        its tip cannot be read) and its fork (b.fork: the one commit of a default branch its own
        commits start from; "" when they start from more than one, or from none). One git command
        reads them all; when it fails (a tip that cannot be read) or reads too much, one each."""
        tips = sorted({b.tip for b in candidates})
        if not tips:
            return
        cap = MAX_OWN * len(tips)
        rc, text = self.reader.git(["rev-list", "--topo-order", "--parents", f"--max-count={cap}"] + tips
                                   + ["--not"] + self.defaults)
        order, parents = [], {}
        for line in text.splitlines() if rc == 0 else ():
            ids = line.split()
            if ids:
                order.append(ids[0])
                parents[ids[0]] = ids[1:]
        if rc != 0 or len(order) >= cap:
            for b in candidates:
                self._walk_one(b)
            return
        for b in candidates:
            reach, todo, forks = set(), [b.tip] if b.tip in parents else [], set()
            while todo:
                commit = todo.pop()
                if commit not in reach:
                    reach.add(commit)
                    for parent in parents[commit]:
                        if parent in parents:
                            todo.append(parent)
                        else:
                            forks.add(parent)             # a commit a default branch holds
            b.own = [c for c in order if c in reach]
            b.fork = next(iter(forks)) if len(forks) == 1 else ""

    def _walk_one(self, b):
        rc, text = self.reader.git(["rev-list", "--topo-order", "--boundary", f"--max-count={MAX_OWN}", b.tip,
                                    "--not"] + self.defaults)
        if rc != 0:
            b.own = None
            return
        rows = text.split()
        b.own = [c for c in rows if not c.startswith("-")]
        forks = [c[1:] for c in rows if c.startswith("-")]
        b.fork = forks[0] if len(forks) == 1 and len(b.own) < MAX_OWN else ""     # a walk cut short: no fork

    def _merged(self, branches, theirs):
        """The keys of the branches that are merged all the same, although no default branch holds
        their tip: merging one into a default branch would leave that branch as it is (a squash or
        a rebase merge); for a teammate's branch, when team sync's test, from its fork, says so."""
        merged = set()
        for b in branches:
            if b.kind != TEAM:
                continue
            default = theirs.get(b.team.get("remote") or "")
            if default:
                cover = merged_ladder.coverage(self.reader, b.tip, default, b.recorded, self.patch_ids)
                b.view = (cover.view_base, cover.view_tip) if cover.view_base and cover.view_tip else ("", "")
                if cover.how:
                    merged.add(b.key)
        local = [b for b in branches if b.kind != TEAM]
        if local and self.defaults and merged_ladder.merge_tree_works():
            trees = self._trees(self.defaults)
            pairs = [(b, d) for b in local for d in self.defaults if trees.get(d)]
            for (b, d), tree in zip(pairs, self._trials([(d, b.tip) for b, d in pairs])):
                if tree and tree == trees[d]:
                    merged.add(b.key)
        return merged

    def _trees(self, commits):
        """{commit: its tree}, or {} when they cannot be read."""
        rc, text = self.reader.git(["rev-parse"] + [c + "^{tree}" for c in commits])
        found = text.split() if rc == 0 else []
        return dict(zip(commits, found)) if len(found) == len(commits) else {}

    def _trials(self, pairs):
        """The tree a clean merge of each (ours, theirs) pair of commits gives, "" for one in conflict
        or that cannot be made: one git command for all of them (git 2.40 or later), else one each."""
        if not pairs:
            return []
        data = "".join(f"{ours} {theirs}\n" for ours, theirs in pairs).encode("ascii")
        rc, text = self.reader.git(["merge-tree", "--stdin", "--write-tree", "--no-messages"], data=data)
        found = _merges(text, len(pairs)) if rc == 0 else None
        if found is not None:
            return found
        out = []
        for ours, theirs in pairs:
            rc, text = self.reader.git(["merge-tree", "--write-tree", "--no-messages", ours, theirs])
            words = text.split()
            out.append(words[0] if rc == 0 and words else "")
        return out

    # ------------------------------------------------------------------ stacking, base and size
    def _stack(self, branches):
        """Each branch's parent (the open branch it is based on), children and base. B is based on
        A when B holds A's tip, or when B's first session started on a commit of A's own work (not
        on the default branch) and A does not hold B's tip. Of several, the one B shares its newest
        commit with; two branches each started on the other's work are neither's parent."""
        own = {b.key: set(b.own) for b in branches}
        by_key = {b.key: b for b in branches}
        maybe = {}
        for b in branches:
            for a in branches:
                if a is b or a.tip == b.tip:
                    continue
                holds = a.tip in own[b.key]
                started = bool(b.recorded) and b.recorded in own[a.key] and b.recorded in own[b.key] \
                    and b.tip not in own[a.key]
                if holds or started:
                    maybe.setdefault(b.key, set()).add(a.key)
        for b in branches:
            parents = [by_key[k] for k in sorted(maybe.get(b.key, ())) if b.key not in maybe.get(k, ())]
            if parents:
                def newest(a, b=b):
                    return next((i for i, c in enumerate(b.own) if c in own[a.key]), len(b.own))
                parent = min(parents, key=lambda a: (newest(a), self._name(a), a.key))
                b.parent = parent.key
                parent.children.append(b.key)
                b.base = b.own[newest(parent)] if newest(parent) < len(b.own) else ""
            elif b.kind == TEAM and b.recorded:
                b.base = b.recorded
            elif b.fork:
                b.base = b.fork                         # its merge base with the default branch
            else:
                rc, text = self.reader.git(["merge-base", b.tip] + self.defaults) if self.defaults else (1, "")
                b.base = text.strip() if rc == 0 else ""
                if not b.base and b.recorded and b.recorded in own[b.key]:
                    b.base = b.recorded                 # no default branch to leave: where its sessions started

    def _sizes(self, branches):
        """Each branch's files and lines added and removed from its base to its tip (for a teammate's
        branch, from where team sync finds the part still to merge), and the paths that differ: one
        git command for all of them, else one each."""
        pairs = []
        for b in branches:
            start, end = b.view if b.view[0] and not b.parent else (b.base, b.tip)
            if start:
                pairs.append((b, start, end))
            else:
                b.unread.append("its base: it shares no commit with the default branch")
        if not pairs:
            return
        data = "".join(f"{end} {start}\n" for _, start, end in pairs).encode("ascii")
        rc, text = self.reader.git(["diff-tree", "--stdin", "--always", "-r", "-z", "--numstat", "--no-renames"],
                                   data=data)
        found = _diffs(text, [end for _, _, end in pairs]) if rc == 0 else None
        for i, (b, start, end) in enumerate(pairs):
            if found is not None:
                entries = found[i]
            else:
                rc, text = self.reader.git(["diff-tree", "-r", "-z", "--numstat", "--no-renames", start, end])
                entries = [e for e in map(_entry, text.split("\0")) if e] if rc == 0 else None
            if entries is None:
                b.unread.append("its size")
                continue
            b.paths = {path for path, _, _ in entries}
            b.size = {"files": len(entries), "added": sum(a for _, a, _ in entries),
                      "removed": sum(r for _, _, r in entries)}

    # ------------------------------------------------------------------ the record's changes
    def _changes(self, b):
        """({path: status}, [symbol]) the record has of the branch's sessions, oldest first, kept to
        the paths that differ from base to tip: for a symbol two sessions changed, the change with
        the stronger contract (the later one when they are alike)."""
        files, symbols = {}, {}
        for s in sorted(b.sessions, key=lambda s: (s["started"], s["id"])):
            changed, _, syms = self.record.changes(s["id"])
            files.update(changed)
            for d in syms:
                old = symbols.get(d["symbol"])
                if old is None or SEVERITY.get(d["contract"], 0) >= SEVERITY.get(old["contract"], 0):
                    symbols[d["symbol"]] = d
        if b.paths is not None:
            files = {p: st for p, st in files.items() if p in b.paths}
            symbols = {k: d for k, d in symbols.items() if _file_of(d.get("file") or k) in b.paths
                       or (d.get("moved_from") and _file_of(d["moved_from"]) in b.paths)}
        kept = [{"symbol": k, "kind": d["kind"], "contract": d["contract"], "reasons": list(d.get("reasons") or []),
                 "file": d.get("file") or _file_of(k), "moved_from": d.get("moved_from") or "", "type": "",
                 "callers": 0, "tests": 0} for k, d in sorted(symbols.items())]
        return dict(sorted(files.items())), kept

    # ------------------------------------------------------------------ callers and tests
    def _callers(self, branches, facts):
        """Each changed symbol's type, callers and tests, from the engine's index of the branch's base
        (the live map's index of that commit), and, for a branch that changes test files, its own copy
        of the code: the base with the branch's changed Python files read at its tip."""
        config = Config(data_dir=os.path.join(self.state.root, "engine"), use_cache=True)
        at = {b.key: (b.view[0] if b.view[0] and not b.parent else b.base) for b in branches}
        wanted = {}
        for b in branches:
            if at[b.key] and facts[b.key][1]:
                wanted.setdefault(at[b.key], set()).update(b.paths or ())
        here = self.here.present(wanted)
        indexes = {}
        for commit, paths in sorted(wanted.items()):
            # the repository's own top folder when it has the commit: the parse cache keeps that index
            sources = ([self.top] if commit in here and self.top != self.common_dir else []) + [self.reader.path]
            indexes[commit] = None
            for source in sources:
                try:
                    indexes[commit], _ = live_index.build_commit(source, commit, config, frozenset(paths))
                    break
                except Exception:                    # an untrusted folder, a commit gone, ...
                    continue
        for b in branches:
            symbols = facts[b.key][1]
            index = indexes.get(at[b.key])
            if not symbols:
                continue
            if index is None:
                b.unread.append("its callers: the code at its base cannot be indexed")
                continue
            base_graph, heads, copy = index.graph, {}, None
            ends = [(None if s["kind"] == "added" else (s["moved_from"] or s["symbol"]),
                     None if s["kind"] == "removed" else s["symbol"]) for s in symbols]
            tests = any(is_test_file(p) and p.endswith(livemap.PYTHON) for p in b.paths or ())
            if tests or any(now and not _kind(base_graph, was) for was, now in ends):
                # the tip's code, read only when needed: a new function's kind, or a test it adds
                view = livemap.branch_view(self.reader.path, "", b.key, b.base, b.tip)
                if view.error:
                    b.unread.append("its changed files at its tip")
                heads = {sym.id: sym.kind for pf in view.head.values() if pf is not None for sym in pf.symbols}
                if tests and not view.error:
                    copy = live_index.view(index, view.head)
            for s, (was, now) in zip(symbols, ends):
                s["type"] = (_kind(base_graph, was) or heads.get(now or "") or _kind(copy, now) or "")
                at_base = _places(base_graph, was)
                s["callers"] = len(at_base)
                tested = _places(copy, now) if copy is not None and now else at_base
                s["tests"] = sum(1 for user, _ in tested if is_test_file(_file_of(user)))
                if self.places:
                    s["used_by"] = sorted({user for user, _ in at_base})
                    s["test_files"] = sorted({_file_of(user) for user, _ in tested if is_test_file(_file_of(user))})

    # ------------------------------------------------------------------ findings and names
    def _shared(self, branches):
        """{branch key: [the open findings it shares with other open branches]}. S2, a branch that
        builds on another, is no shared finding: parent and children say it."""
        owner = {s["id"]: b.key for b in branches for s in b.sessions}
        out = {}
        for f in self.record.findings(self.repo_id):
            if f["rule"] == "S2":
                continue
            sessions = set(f["sessions"] or []) | {f.get("changer"), f.get("receiver")}
            involved = {owner[s] for s in sessions if s in owner}
            if len(involved) < 2:
                continue
            for key in sorted(involved):
                out.setdefault(key, []).append({"key": f["key"], "rule": f["rule"], "strength": f["strength"],
                                                "symbol": f["symbol"] or "", "file": f["file"] or "",
                                                "with": sorted(involved - {key})})
        return out

    def _name(self, b):
        if b.kind == TEAM and b.team:
            return mergeorder.name(dict(b.sessions[0], people=b.team.get("people") or [],
                                        own=bool(b.team.get("own"))), b.key)
        return mergeorder.name(b.sessions[0], b.key)

    def _agents(self, b):
        if b.kind == TEAM and b.team:
            return sorted(set(b.team.get("agents") or []))
        return sorted({s["agent"] for s in b.sessions})


def _merges(text, count):
    """The trees `git merge-tree --stdin` gives for `count` merges, "" for each one in conflict;
    None when its output does not read as that many."""
    tokens, out, i = text.split("\0"), [], 0
    while len(out) < count:
        if i + 1 >= len(tokens) or tokens[i] not in ("0", "1") or not _is_oid(tokens[i + 1]):
            return None
        status, tree, i = tokens[i], tokens[i + 1], i + 2
        while i < len(tokens) and tokens[i]:
            i += 1                                  # the files in conflict
        i += 1                                      # the empty field that ends one merge
        out.append(tree if status == "1" else "")
    return out


def _diffs(text, ends):
    """[[(path, added, removed)] for each pair] from `git diff-tree --stdin --always -z --numstat`,
    given the commit each pair's diff is of, in order; None when the output does not read as one
    diff each (git leaves out a pair whose first commit it cannot read)."""
    out = []
    for token in text.split("\0"):
        if not token:
            continue
        if "\t" not in token:                       # the commit the next diff is of
            if len(out) == len(ends) or token != ends[len(out)]:
                return None
            out.append([])
            continue
        entry = _entry(token)
        if entry is None or not out:
            return None
        out[-1].append(entry)
    return out if len(out) == len(ends) else None


def _entry(token):
    """(path, added, removed) of one `--numstat -z` entry; a binary file's lines count 0."""
    parts = token.split("\t", 2)
    if len(parts) != 3 or not parts[2]:
        return None
    return parts[2], int(parts[0]) if parts[0].isdigit() else 0, int(parts[1]) if parts[1].isdigit() else 0


def _is_oid(text):
    return len(text) in (40, 64) and all(c in "0123456789abcdef" for c in text)


def _file_of(symbol):
    return symbol.split("::", 1)[0]


def _kind(graph, symbol):
    """The engine's kind of a symbol ("function", "method", "class"), or "" when the graph has none."""
    node = graph.nodes.get(symbol) if graph is not None and symbol else None
    return (node or {}).get("data", {}).get("kind", "") if node and node.get("type") == "symbol" else ""


def _places(graph, target):
    """[(user, line)]: the places in `graph` that call `target` or inherit it; a use with no line
    known counts once."""
    if graph is None or not target or target not in graph.nodes:
        return []
    out = set()
    for etype in USES:
        for user in graph.predecessors(target, etype):
            if user != target:
                out.update((user, line) for line in graph.edge_info(user, target, etype).get("lines") or [0])
    return sorted(out)
