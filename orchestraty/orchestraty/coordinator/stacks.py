"""Stacked work for the coordinator: which live sessions build on another's open branch, and what
that branch did since, read from git for rules.stacks.

A local session (the child: a worktree here, with a base commit) builds on another live session
(the parent: a worktree here, a teammate's branch or a cloud agent's) when the child's base is on
the parent's own work: reachable from the parent's tip, not from the parent's base, and not on the
default branch. Two sessions on one branch, or in one folder, are not a stack. A parent whose tip
the default branch holds is merged, and so is one whose branch the record has merged (a squash or
a rebase, as know/merges.py finds it): the stack is over, and gives no S1 or S2, but the child's
copy still holds part of the parent's work, so no other rule tells it of what it has.

Every answer is kept by the commit and blob ids it was asked about, which never change: which
commit is an ancestor of which, the parent's commits a child's copy lacks, the contract changes
from the newest commit both hold to the parent's tip (the engine's parses and the live map's
``analyse``, each version of a file parsed once), and the commits that changed each function. So
a pass asks git again only about what moved. git runs read-only, where the commits are: in the
repository for a parent here, in the shadow repository (which reads the repository's objects) for
a teammate's or a cloud agent's branch.
"""
import os
import re

from orch_engine.ingest import MAX_BLOB_BYTES, read_blobs
from orch_engine.track import file_fingerprint

from orchestraty import gitio, remote, sessionkinds
from orchestraty.know import merges
from orchestraty.livemap import changes as git_changes
from orchestraty.livemap.index import ParseCache
from orchestraty.livemap.map import PYTHON, analyse
from orchestraty.rules import stacks as rules

MAX_COMMITS = 200            # the parent's commits a child's copy lacks, read at most
MAX_KEPT = 20000             # answers kept, each cache, before it starts again
CHUNK = 64                   # blobs read in one git cat-file
UNKNOWN = object()           # a version of a function that cannot be told
_HEX = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def _norm(path):
    return os.path.normcase(os.path.normpath(path))


def _file_of(symbol):
    return symbol.split("::", 1)[0]


def _version(entry):
    """A function's version as two copies are compared: its signature and body, or None for none."""
    return None if entry is None else (entry.get("sig_hash"), entry.get("body_hash"))


class StackWatch:
    def __init__(self, state, log):
        self.state, self.log = state, log
        self.cache = ParseCache(limit=2000)
        self._ancestors, self._lacks, self._changed, self._prints, self._bytes, self._blobs = {}, {}, {}, {}, {}, {}
        self._last = {}                                  # common folder -> the stacks of the last pass that read

    # ------------------------------------------------------------------ the rules, with stacks
    def evaluate(self, found, ids, sessions, views, graphs, common_dir, team_tip=None, merged=None):
        """The findings `found` of one repository's other rules, with stacked work's (rules.stacks).
        team_tip(sid): a teammate's branch's tip commit (its view may be of a merge result);
        merged(sid, branch): whether the record has that session's branch merged."""
        try:
            stacks = self.stacks(ids, sessions, views, common_dir, team_tip, merged)
            self._last[_norm(common_dir)] = stacks
        except (gitio.GitError, gitio.UntrustedRepositoryError, OSError, RuntimeError, ValueError) as exc:
            self.log.info("stacked work of %s not read this pass: %s", common_dir, exc)
            stacks = self._last.get(_norm(common_dir), [])
        for cache in (self._ancestors, self._lacks, self._changed, self._prints, self._bytes, self._blobs):
            if len(cache) > MAX_KEPT:
                cache.clear()
        return rules.evaluate(found, stacks, views, graphs)

    def stacks(self, ids, sessions, views, common_dir, team_tip=None, merged=None):
        """[rules.stacks.Stack] for the live sessions `ids` of one repository."""
        local = [sid for sid in ids if sessions[sid]["agent"] not in sessionkinds.REMOTE
                 and sessions[sid].get("worktree") and _HEX.match(sessions[sid].get("base_commit") or "")]
        here = next((sessions[sid]["worktree"] for sid in local if os.path.isdir(sessions[sid]["worktree"])), "")
        if not here:
            return []
        heads = {_norm(w["path"]): w["head"] for w in git_changes.worktrees(here)}
        shadow = remote.Shadow(self.state, common_dir)
        far = shadow.path if shadow.exists() else None
        tips = {}                                        # session id -> (its tip, where git reads it)
        for sid in ids:
            s = sessions[sid]
            if s["agent"] in sessionkinds.REMOTE:
                tip = ((team_tip(sid) if team_tip is not None else "") if s["agent"] == sessionkinds.TEAM
                       else getattr(views.get(sid), "tip", "")) or ""
                if far and _HEX.match(tip):
                    tips[sid] = (tip, far)
            elif s.get("worktree") and _HEX.match(heads.get(_norm(s["worktree"]), "")):
                tips[sid] = (heads[_norm(s["worktree"])], here)
        gitdirs = {here: common_dir, far: far}
        defaults, names = {}, {}                         # where -> the default branch's commits, and names

        def default(where):
            if where not in defaults:
                defaults[where] = merges.default_commits(gitdirs.get(where) or where, self._run)
            return defaults[where]

        def default_names(where):
            if where not in names:
                names[where] = merges.default_names(gitdirs.get(where) or where, self._run)
            return names[where]
        out = []
        for c in local:
            child = sessions[c]
            base, head = child["base_commit"], tips.get(c, ("", ""))[0]
            if not head:
                continue
            for p in sorted(tips):
                parent = sessions[p]
                tip, where = tips[p]
                if p == c:
                    continue
                try:
                    over = self._parent_of(child, parent, base, tip, where, default,
                                           merged is not None and merged(p, parent.get("branch") or ""),
                                           default_names)
                    if over is None:
                        continue
                    out.append(self._stack(c, p, child, parent, base, head, tip, where, here, views, over))
                except (gitio.GitError, gitio.UntrustedRepositoryError) as exc:
                    self.log.info("stacked work of %s on %s not read: %s", c[:8], p[:8], exc)
                    continue
                break                                    # one parent: the first whose own work holds the base
        return out

    def _parent_of(self, child, parent, base, tip, where, defaults, merged=False, default_names=None):
        """None when `parent` (a session row, its tip read in `where`) is not the branch `child` builds
        on; else whether that stack is over: the parent is merged into the default branch (its tip
        is there, or `merged`: the record has its branch merged, by a squash or a rebase). A session
        on the default branch itself is no branch to build on, whatever its commits."""
        remote_kind = parent["agent"] in sessionkinds.REMOTE
        if not remote_kind and ((parent.get("branch") and parent.get("branch") == child.get("branch"))
                                or _norm(parent.get("worktree") or "") == _norm(child.get("worktree") or "")):
            return None                                  # one branch, or one folder: one line of work
        if not remote_kind and default_names is not None and (parent.get("branch") or "") in default_names(where):
            return None
        own = parent.get("base_commit") or ""
        if own == base or not self._ancestor(where, base, tip):
            return None
        if _HEX.match(own) and not self._ancestor(where, own, base):
            return None                                  # the base is not on the parent's own work
        over = bool(merged) or any(self._ancestor(where, tip, d) for d in defaults(where))
        if not over and any(self._ancestor(where, base, d) for d in defaults(where)):
            return None                                  # it builds on the default branch
        return over

    def _stack(self, c, p, child, parent, base, head, tip, where, here, views, over=False):
        shared, commits = self._lacking(where, tip, head)
        changes = self._changes(where, shared, tip, commits) if commits and not over else {}
        pv, cv = views.get(p), views.get(c)

        def same(symbol):
            a, b = self._copy(where, pv, symbol), self._copy(here, cv, symbol)
            if a is UNKNOWN or b is UNKNOWN:
                return None
            if a is None or b is None:
                return a is None and b is None
            return (a.get("sig_hash"), a.get("body_hash")) == (b.get("sig_hash"), b.get("body_hash"))

        def same_file(path):
            a, b = self._blob_of(where, pv, path), self._blob_of(here, cv, path)
            return None if a is UNKNOWN or b is UNKNOWN else a == b

        def built_on(symbol):
            """The parent changed the function before `shared` (it is one way at the parent's base and
            another there) and its copy has it as its tip does: none of its change waits uncommitted."""
            versions = [self._at(where, at, symbol) for at in (parent.get("base_commit") or "", shared, tip)]
            now = self._copy(where, pv, symbol)
            if any(v is UNKNOWN for v in versions + [now]):
                return None
            then, held, last = (_version(v) for v in versions)
            return then != held and _version(now) == last
        return rules.Stack(child=c, parent=p, base=base, head=head, tip=tip, shared=shared, commits=commits,
                           changes=changes, same=same, same_file=same_file, built_on=built_on, over=over,
                           child_branch=child.get("branch") or "", parent_branch=parent.get("branch") or "")

    # ------------------------------------------------------------------ git, kept by commit ids
    def _git(self, where, args):
        return gitio.run(args, where)

    def _run(self, args, cwd):
        """(returncode, stdout): git for know.merges' ref reader, which asks only in a reftable repository."""
        try:
            return 0, gitio.run(args, cwd)
        except gitio.GitError as exc:
            return exc.returncode or 1, ""

    def _ancestor(self, where, older, newer):
        """Whether `older` is an ancestor of `newer` (or the same commit): no commit of it is
        outside `newer`."""
        key = (where, older, newer)
        if key not in self._ancestors:
            self._ancestors[key] = older == newer or not self._git(where, ["rev-list", "-n", "1", older, "--not",
                                                                            newer]).strip()
        return self._ancestors[key]

    def _lacking(self, where, tip, head):
        """(the newest commit both hold, [the parent's commits the child's copy lacks, oldest first])."""
        key = (where, tip, head)
        if key not in self._lacks:
            shared = self._git(where, ["merge-base", tip, head]).strip()
            listed = self._git(where, ["rev-list", "--reverse", f"--max-count={MAX_COMMITS}", tip, "--not", head])
            self._lacks[key] = (shared, [c for c in listed.split() if _HEX.match(c)])
        return self._lacks[key]

    def _changes(self, where, shared, tip, commits):
        """{function as `shared` has it: its contract change} from `shared` to `tip`, as the live map
        rates a session's change, each with the commits that changed it, oldest first."""
        key = (where, shared, tip)
        if key not in self._changed:
            files = git_changes.commit_diff(where, shared, tip)
            python = sorted(p for p in files if p.endswith(PYTHON))
            old, new = git_changes.blob_ids(where, shared, python), git_changes.blob_ids(where, tip, python)
            self._read(where, list(old.values()) + list(new.values()))
            base = {p: self._parse(where, p, old.get(p)) for p in python}
            head = {p: self._parse(where, p, new.get(p)) for p in python}
            order = {c: i for i, c in enumerate(commits)}
            out = {}
            for sym, ch in analyse(base, head).items():
                if ch.kind == "added" or (ch.contract not in rules.CONTRACTS and ch.kind not in ("removed", "moved")):
                    continue
                origin = ch.moved_from or sym
                out[origin] = {"kind": ch.kind, "contract": ch.contract, "reasons": list(ch.reasons),
                               "moved_to": sym if ch.moved_from else "",
                               "commits": self._commits_of(where, shared, tip, origin, sym, order)}
            self._changed[key] = out
        return self._changed[key]

    def _commits_of(self, where, shared, tip, origin, now, order):
        """The commits from `shared` to `tip` that changed the function's signature, removed or moved
        it (`origin`: as `shared` has it, `now`: as `tip` has it), oldest first; those that changed
        its body when none changed its signature."""
        found, body = set(), set()
        for path, symbol in sorted({(_file_of(origin), origin), (_file_of(now), now)}):
            out = self._git(where, ["log", "--no-merges", "--no-renames", "--raw", "--no-abbrev", "--format=%x01%H",
                                    f"{shared}..{tip}", "--", path])
            for chunk in out.split("\x01")[1:]:
                lines = chunk.split("\n")
                commit = lines[0].strip()
                raw = next((x for x in lines[1:] if x.startswith(":")), "")
                fields = raw.split("\t", 1)[0].split()
                if not _HEX.match(commit) or len(fields) < 5:
                    continue
                self._read(where, [fields[2], fields[3]])
                before, after = self._symbols(where, path, fields[2]), self._symbols(where, path, fields[3])
                if before is None or after is None:
                    continue
                a, b = before.get(symbol), after.get(symbol)
                if (a is None) != (b is None) or (a is not None and a.get("sig_hash") != b.get("sig_hash")):
                    found.add(commit)
                elif a is not None and a.get("body_hash") != b.get("body_hash"):
                    body.add(commit)
        return sorted(found or body, key=lambda c: (order.get(c, len(order)), c))

    def _read(self, where, blobs):
        wanted = [b for b in dict.fromkeys(blobs) if b and _HEX.match(b) and (where, b) not in self._bytes]
        for i in range(0, len(wanted), CHUNK):
            part = wanted[i:i + CHUNK]
            try:
                got = read_blobs(where, part)
            except (RuntimeError, ValueError, OSError):
                got = {}
            for b in part:
                self._bytes[(where, b)] = got.get(b)

    def _parse(self, where, path, blob):
        if not blob:
            return None
        data = self._bytes.get((where, blob))
        if data is None or len(data) > MAX_BLOB_BYTES:
            return None
        return self.cache.get(path, data, blob)

    def _symbols(self, where, path, blob):
        """{symbol id: fingerprint entry} of a file as `blob` has it ({} for none), or None when it
        cannot be told (not read, too large, or not parsing)."""
        if not blob or not _HEX.match(blob) or not blob.strip("0"):
            return {}
        key = (where, path, blob)
        if key not in self._prints:
            self._read(where, [blob])
            pf = self._parse(where, path, blob)
            self._prints[key] = None if pf is None or pf.error else file_fingerprint(pf)["symbols"]
        return self._prints[key]

    def _blob_of(self, where, view, path):
        """The blob id of a file as a session's copy has it ("" for none), UNKNOWN when not known."""
        if view is None:
            return UNKNOWN
        if path in view.files:
            if view.files[path] == "D":
                return ""
            return view.head_blobs.get(path) or UNKNOWN
        key = (where, view.base, path)
        if key not in self._blobs:
            self._blobs[key] = git_changes.blob_ids(where, view.base, [path]).get(path, "")
        return self._blobs[key]

    def _at(self, where, commit, symbol):
        """A function as `commit` has it: its fingerprint entry, None when the commit has no such
        function, UNKNOWN when that cannot be told."""
        path = _file_of(symbol)
        if not _HEX.match(commit or "") or not path.endswith(PYTHON):
            return UNKNOWN
        key = (where, commit, path)
        if key not in self._blobs:
            self._blobs[key] = git_changes.blob_ids(where, commit, [path]).get(path, "")
        found = self._symbols(where, path, self._blobs[key])
        return UNKNOWN if found is None else found.get(symbol)

    def _copy(self, where, view, symbol):
        """A function as a session's copy has it: its fingerprint entry, None when the copy has no
        such function, UNKNOWN when that cannot be told. A file the session changed is read from its
        view (its working copy, or a branch's tip); any other from its base commit."""
        path = _file_of(symbol)
        if view is None or not path.endswith(PYTHON):
            return UNKNOWN
        if path in view.files:
            if path not in view.head:
                return UNKNOWN
            pf = view.head[path]
            if pf is None:
                return None                              # the file is gone from that copy
            if pf.error:
                return UNKNOWN
            return file_fingerprint(pf)["symbols"].get(symbol)
        key = (where, view.base, path)
        if key not in self._blobs:
            self._blobs[key] = git_changes.blob_ids(where, view.base, [path]).get(path, "")
        found = self._symbols(where, path, self._blobs[key])
        return UNKNOWN if found is None else found.get(symbol)
