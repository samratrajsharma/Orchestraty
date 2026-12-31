"""``orch blame``: from a line, or from a change to a function's contract, back to the session, the
agent and the task that made it.

``orch blame <file>[:<line>[-<end>]]`` runs git blame, in its porcelain form, on those lines of the
file as the working copy has it (as the current commit has it when the file is gone from there),
and tells for each commit the sessions that made it, as ``know.commits`` matches them, and how:

* ``made``: the session made the commit itself, in its worktree, or on its branch (a cloud agent's
  or a teammate's), or a teammate's record says their session made it (``share.commits: pushed``):
  then it is named by their handle and branch, with the agent their record gives;
* ``rebased``: the session made a commit with the same change (patch id), and this copy is on its
  branch now, or its branch was merged by a rebase (``know.merges``);
* ``cherry-picked``: such a copy anywhere else;
* ``squashed``: the commit's change is the session's whole range, as a squash merge of its branch.

Each session comes with its agent, branch and kind, and its task line if it has one. A commit no
session made says "not made in a session Orchestraty saw", and a line not committed yet says so.

``orch blame <path>::<name>`` (a function or class, named as ``orch findings`` names it, the path
from the repository's top) tells the history of its contract on the current branch, newest first:
each commit that changed its signature, renamed it, moved it to another file or removed it, back
to the commit that added it. The engine parses the file at the commit and at its first parent
(each version once: parses are kept by blob id for the run), the live map's ``analyse`` says what
changed, as it does for a session's work, and ``contracts.classify`` rates a signature change. A
rename, which the engine leaves as one function removed and another added, is one here when the
two have the same body and kind and are the only such pair in the commit. Each change comes with
the sessions that made its commit and the findings it caused in the record: those about that
function whose changer is one of those sessions, each with the oldest such change (the record does
not say which commit caused a finding; the function's adding causes none). At most MAX_WALK
commits are read.

It reads the record and git without writing to either, and runs only local git commands; the
repository's own filter programs and hooks do not run. It never shows an author or an email (git
blame shows them to anyone who wants them), a line's content, a diff or a commit message: commit
ids, times, paths, functions, sessions, agents, branches and rule ids only. A task line is people's
words: it comes only with ``with_lines``, which the command asks for on a terminal and for
``--with-lines``.
"""
import calendar
import os
import re
import time
from datetime import datetime

from orch_engine.ingest import MAX_BLOB_BYTES, read_blobs
from orch_engine.track import file_fingerprint

from orchestraty import adapters, feedback, gitio, mergeorder, sessionkinds
from orchestraty.coordinator.record import Record, repo_name
from orchestraty.delivery.notes import printable
from orchestraty.feedback import Refused
from orchestraty.know import commits, merges
from orchestraty.livemap.contracts import BREAKING, COMPATIBLE, classify, worst
from orchestraty.livemap.index import ParseCache
from orchestraty.livemap.map import analyse

BLAME_SCHEMA = 1
MAX_WALK = 500                  # commits of a function's files read, at most
MAX_NAME = 120
CHUNK = 64                      # blobs read in one git cat-file
ZONE = None                     # a fixed time zone to tell times in instead of the computer's (tests)
NOT_SEEN = "not made in a session Orchestraty saw"
PYTHON = (".py",)
MADE, REBASED, CHERRY_PICKED, SQUASHED = "made", "rebased", "cherry-picked", "squashed"
CHANGES = ("signature", "renamed", "moved", "removed", "added")
TIED = {commits.REFLOG: "in its worktree", commits.EVENTS: "in a worktree it shared, the only session with events then",
        commits.SHARED: "in a worktree it shared, given to each session there", commits.BRANCH: "on its branch",
        commits.RECORD: "as its teammate's record says"}
_HEADER = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64}) (\d+) (\d+)(?: (\d+))?$")
_LINES = re.compile(r"^(.+):(\d+)(?:-(\d+))?$")
_ONLY = re.compile(r"has only (\d+) lines?")
_ZERO = re.compile(r"^0+$")
_KEPT = re.compile(r"^renamed to (\S+), kept under its old name$")


def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def _seconds(iso):
    return calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))


def _stamp(iso):
    """Wed 23 Dec 2026 10:12, local time."""
    seconds = _seconds(iso)
    t = datetime.fromtimestamp(seconds, ZONE) if ZONE is not None else datetime.fromtimestamp(seconds)
    return f"{t:%a} {t.day} {t:%b} {t.year} {t:%H:%M}"


def _git(top, args):
    """(returncode, stdout as text) of a local git command that only reads, run in `top`."""
    rc, out = commits.git(top, args)
    return rc, out.decode("utf-8", "replace")


# ------------------------------------------------------------------------------- where
def _worktree(folder):
    while folder and not os.path.isdir(folder) and os.path.dirname(folder) != folder:
        folder = os.path.dirname(folder)                    # a file gone with its folder
    try:
        info = gitio.worktree_info(folder)
    except (gitio.GitError, gitio.UntrustedRepositoryError) as exc:
        raise Refused(str(exc)) from None
    if info is None:
        raise Refused(f"{folder} is in no git repository: run it in one")
    return info


def _repository(info):
    return {"name": repo_name(info["common_dir"]), "common_dir": info["common_dir"], "worktree": info["top"],
            "branch": info["branch"], "head": info["head"]}


def collect(state, target, here=None, limit=0, now=None, with_lines=False):
    """What orch blame says about `target`: lines of a file (a path, with :line or :start-end) or the
    history of a function's contract (path::name, the path from the repository's top). `limit`: at
    most that many line ranges or changes (0: all). Reads the record and git without writing."""
    here = os.path.abspath(here or os.getcwd())
    now = time.time() if now is None else now
    if limit < 0:
        raise Refused("--limit takes 0 (all) or more")
    if "::" in target:
        return _function(state, target, here, limit, now, with_lines)
    return _lines(state, target, here, limit, now, with_lines)


# ------------------------------------------------------------------------------- lines
def _lines(state, target, here, limit, now, with_lines):
    path, start, end = target, None, None
    m = _LINES.match(target)
    if m and not os.path.exists(os.path.join(here, target)):     # a file named a.py:3 is a file
        path, start, end = m.group(1), int(m.group(2)), int(m.group(3) or m.group(2))
        if start < 1 or end < start:
            raise Refused(f"{printable(target, MAX_NAME)}: lines are counted from 1, and a range goes up")
    full = os.path.normpath(os.path.join(here, path))
    if os.path.isdir(full):
        raise Refused(f"{full} is a folder: name a file")
    info = _worktree(os.path.dirname(full))
    rel = os.path.relpath(full, info["top"]).replace(os.sep, "/")
    if rel == os.pardir or rel.startswith("../"):
        raise Refused(f"{full} is not in the repository at {info['top']}")
    data = {"schema": BLAME_SCHEMA, "as_of": _iso(now), "of": "lines", "repository": _repository(info), "path": rel,
            "lines": {"start": start, "end": end}, "history": True, "ranges": [], "commits": [], "limited": False}
    args = ["blame", "--porcelain"] + (["-L", f"{start},{end}"] if start else [])
    if not os.path.isfile(full):
        args.append("HEAD")                                 # gone from the working copy: as the commit has it
    try:
        out = gitio.Filters().run(args + ["--", rel], info["top"], text=False)
    except gitio.UntrustedRepositoryError as exc:
        raise Refused(str(exc)) from None
    except gitio.GitError as exc:
        said = exc.stderr or str(exc)
        if "no such path" in said or "bad revision" in said or "no such ref" in said:
            data["history"] = False                         # a file no commit of this branch has
            return data
        only = _ONLY.search(said)
        if only:
            raise Refused(f"{rel} has only {only.group(1)} lines") from None
        raise Refused(f"git blame could not read {rel}: {said.strip()[:200]}") from None
    by_line, times = _porcelain(out)
    ranges = []
    for line in sorted(by_line):
        commit = None if _ZERO.match(by_line[line]) else by_line[line]      # none: not committed yet
        if ranges and ranges[-1]["commit"] == commit and ranges[-1]["end"] == line - 1:
            ranges[-1]["end"] = line
        else:
            ranges.append({"start": line, "end": line, "commit": commit})
    if limit and len(ranges) > limit:
        ranges, data["limited"] = ranges[:limit], True
    data["ranges"] = ranges
    wanted = list(dict.fromkeys(r["commit"] for r in ranges if r["commit"]))
    with _Sessions(state, info["top"], with_lines) as who:
        who.fill(wanted)
        data["commits"] = [{"commit": c, "time": _iso(times[c]) if c in times else None, "sessions": who.of(c)}
                           for c in wanted]
    return data


def _porcelain(out):
    """({final line: commit}, {commit: committer time}) from git blame --porcelain's bytes: only the
    header lines and the committer's time are read; the lines' content, authors and summaries never."""
    by_line, times, current = {}, {}, None
    for raw in out.split(b"\n"):
        if not raw or raw.startswith(b"\t"):
            continue                                        # a line's content
        text = raw.decode("ascii", "replace")
        m = _HEADER.match(text)
        if m:
            current = m.group(1)
            by_line[int(m.group(3))] = current
        elif current and text.startswith("committer-time "):
            try:
                times[current] = int(text.split()[1])
            except (IndexError, ValueError):
                pass
    return by_line, times


# ------------------------------------------------------------------------------- the sessions of commits
class _Sessions:
    """The sessions that made commits, as know.commits matches them, with how and their task lines."""

    def __init__(self, state, top, with_lines):
        self.state, self.top, self.lines = state, top, with_lines
        self.record = Record(state.record, readonly=True) if os.path.exists(state.record) else None
        self.found, self.rebased, self._declared, self._refs = {}, set(), None, {}

    def __enter__(self):
        if self.record is not None:
            for (sid, _), got in merges.recorded(self.record).items():
                m = got.get(merges.MERGED)
                if m and m[1].get("how") == "rebase":
                    self.rebased.add(sid)                   # its branch was merged by a rebase
        return self

    def __exit__(self, *exc):
        if self.record is not None:
            self.record.close()

    def fill(self, commit_ids):
        """Match these commits to sessions, in one go (patch ids worked out in one git run)."""
        wanted = [c for c in dict.fromkeys(commit_ids) if c and c not in self.found]
        if not wanted:
            return
        if self.record is None:
            self.found.update({c: [] for c in wanted})
            return
        for c, found in commits.sessions_of_commits(self.record, wanted, git_dir=self.top).items():
            self.found[c] = [self.session(c, m) for m in found]

    def of(self, commit):
        return self.found.get(commit, [])

    def session(self, commit, m):
        row = self.record.session(m.session)
        team = self.record.team_session(m.session) if m.kind == "team" else None
        if m.how == commits.RECORD:                     # their record named it: their handle and branch
            named = {"agent": sessionkinds.TEAM, "branch": m.branch, "people": [] if m.own else [m.person],
                     "own": m.own}
        else:
            named = dict(row, people=team["people"], own=bool(team["own"])) if row and team else row
        how = MADE if m.matched == commits.COMMIT else SQUASHED if m.matched == commits.RANGE else self.copy(commit, m)
        out = {"session": m.session, "name": mergeorder.name(named, m.session), "agent": m.agent, "kind": m.kind,
               "branch": m.branch, "how": how, "tied": m.how, "its_commit": m.commit, "shared": m.shared}
        out["ticket"], line = self.task(m.session, team)
        if self.lines:
            out["task"] = line
        return out

    def copy(self, commit, m):
        """A copy of one of the session's commits (the same patch id): rebased when it is on the
        session's branch now or its branch was merged by a rebase, else cherry-picked."""
        if m.session in self.rebased:
            return REBASED
        ref = self.ref(m.branch, m.kind)
        if ref and _git(self.top, ["merge-base", "--is-ancestor", commit, ref])[0] == 0:
            return REBASED
        return CHERRY_PICKED

    def ref(self, branch, kind):
        """The ref of a session's branch in this repository, or "" when it has none now."""
        if not branch:
            return ""
        if branch not in self._refs:
            name = f"refs/remotes/{branch}" if kind in ("cloud", "team") else f"refs/heads/{branch}"
            rc, _ = _git(self.top, ["rev-parse", "-q", "--verify", name + "^{commit}"])
            self._refs[branch] = name if rc == 0 else ""
        return self._refs[branch]

    def task(self, sid, team):
        """(ticket, task line): a teammate's from their record, else what its user confirmed with
        orch team task, else the latest line it declared with its work."""
        if team is not None:
            task = team["task"] if isinstance(team["task"], dict) else {}
            return str(task.get("ticket") or ""), str(task.get("line") or "")
        confirmed = self.record.confirmed(sid)
        if confirmed and (confirmed["ticket"] or confirmed["line"]):
            return confirmed["ticket"], confirmed["line"]
        if self._declared is None:
            self._declared = {}
            for d in self.record.declarations():           # oldest first: the latest wins
                if d.get("task"):
                    self._declared[d["session_id"]] = d["task"]
        return "", self._declared.get(sid, "")

    def findings(self, symbols, sessions):
        """The findings in the record about one of `symbols` whose changer (or, with none, one of its
        sessions) is one of `sessions`; latent ones left out, as orch findings leaves them out."""
        if self.record is None or not sessions:
            return []
        out = []
        for symbol in sorted(s for s in symbols if s):
            for row in self.record.db.execute("SELECT key FROM findings WHERE symbol = ? ORDER BY first_seen, key",
                                              (symbol,)).fetchall():
                x = self.record.finding(row["key"])
                if x is None or x["detail"].get("latent"):
                    continue
                makers = [x["changer"]] if x["changer"] else list(x["sessions"])
                if any(s in sessions for s in makers):
                    out.append({"key": x["key"], "rule": x["rule"], "strength": x["strength"],
                                "what": feedback.what(x), "open": x["state"] == "open",
                                "with": [s for s in x["sessions"] if s not in sessions]})
        return out


def findings_caused(state, top, symbols, sessions):
    """The findings in the record about one of `symbols` whose changer (or, with none, one of its
    sessions) is one of `sessions`, latent ones left out: what orch blame says changes caused, for
    the repository whose worktree is `top`. Reads the record without writing to it."""
    with _Sessions(state, top, False) as who:
        return who.findings(set(symbols), set(sessions))


# ------------------------------------------------------------------------------- a function's contract
def _function(state, target, here, limit, now, with_lines):
    path, _, qual = target.partition("::")
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if not path or not qual or path.startswith(("/", "../")):
        raise Refused(f"{printable(target, MAX_NAME)}: name a function as path::name, the path from the "
                      "repository's top, as orch findings names it")
    if not path.endswith(PYTHON):
        raise Refused(f"{printable(path, MAX_NAME)} is not a Python file: the history of a contract is told for "
                      "Python functions and classes (orch blame on the file tells its lines)")
    info = _worktree(here)
    symbol = f"{path}::{qual}"
    data = {"schema": BLAME_SCHEMA, "as_of": _iso(now), "of": "function", "repository": _repository(info),
            "symbol": symbol, "exists": False, "history": bool(info["head"]), "changes": [], "walked": 0,
            "complete": True, "limited": False}
    if not info["head"]:
        return data                                         # a branch with no commit yet
    walk = _Walk(info["top"], info["head"])
    data["exists"] = (walk.symbols(path, walk.blob_at(info["head"], path)) or {}).get(symbol) is not None
    changes, data["complete"] = walk.history(symbol, limit)
    data["walked"] = walk.walked
    data["limited"] = bool(limit) and len(changes) >= limit and not data["complete"]
    with _Sessions(state, info["top"], with_lines) as who:
        who.fill([c["commit"] for c in changes])
        told = set()
        for c in reversed(changes):                         # a finding goes with the first change that can explain it
            c["sessions"] = who.of(c["commit"])
            found = [] if c["change"] == "added" else who.findings({c["symbol"], c["was"]},
                                                                   {s["session"] for s in c["sessions"]})
            c["findings"] = [f for f in found if f["key"] not in told]
            told.update(f["key"] for f in c["findings"])
    data["changes"] = changes
    return data


class _Walk:
    """A function's history through the commits of its files, newest first, each version of a file
    parsed once."""

    def __init__(self, top, head):
        self.top, self.head = top, head
        self.cache = ParseCache()
        self.prints, self.bytes, self.walked = {}, {}, 0

    def blob_at(self, commit, path):
        rc, out = _git(self.top, ["rev-parse", "-q", "--verify", f"{commit}:{path}"])
        return out.strip() if rc == 0 else ""

    def _read(self, blobs, ahead=False):
        """Read `blobs` not read yet, CHUNK in one git cat-file; one that cannot be read is None (not
        told). With `ahead`, a read ahead of the walk: a part that cannot be read is left unread, for
        the walk to read each of its blobs alone when it comes to it."""
        wanted = [b for b in dict.fromkeys(blobs) if b and not _ZERO.match(b) and b not in self.bytes]
        for i in range(0, len(wanted), CHUNK):
            part = wanted[i:i + CHUNK]
            try:
                self.bytes.update(read_blobs(self.top, part))
            except (RuntimeError, ValueError, OSError):
                if ahead:
                    continue
            for b in part:
                self.bytes.setdefault(b, None)               # not read: not told

    def symbols(self, path, blob):
        """{symbol id: fingerprint entry} of the file `path` as the blob has it; {} for no blob,
        None when it cannot be told (too large, not read, or not Python that parses)."""
        if not blob or _ZERO.match(blob):
            return {}
        key = (path, blob)
        if key not in self.prints:
            if blob not in self.bytes:
                self._read([blob])
            data = self.bytes.get(blob)
            if data is None or len(data) > MAX_BLOB_BYTES or not path.endswith(PYTHON):
                self.prints[key] = None
            else:
                pf = self.cache.get(path, data, blob)
                self.prints[key] = None if pf.error else file_fingerprint(pf)["symbols"]
        return self.prints[key]

    def log(self, path, start):
        """[(commit, parent, committer time, blob before, blob after)] of the commits on `start`'s
        history that changed `path`, newest first, merges left out (their branches' commits are in)."""
        rc, out = _git(self.top, ["log", "--no-merges", "--no-renames", "--raw", "--no-abbrev",
                                  "--format=%x01%H %P %ct", start, "--", path])
        if rc != 0:
            raise Refused(f"git log could not read the history of {path}")
        found = []
        for chunk in out.split("\x01")[1:]:
            lines = chunk.split("\n")
            head = lines[0].split()
            raw = next((x for x in lines[1:] if x.startswith(":")), "")
            fields = raw.split("\t", 1)[0].split()
            if len(head) < 2 or len(fields) < 5:
                continue
            found.append((head[0], head[1] if len(head) > 2 else "", int(head[-1]), fields[2], fields[3]))
        return found

    def changed(self, commit, parent):
        """({symbol id: SymbolChange} over the Python files the commit changed, as the live map's
        analyse sees them, {id: entry} before, {id: entry} after)."""
        args = ["diff-tree", "-r", "--no-renames", "--raw", "--no-abbrev"] + ([parent, commit] if parent
                                                                              else ["--root", commit])
        rc, out = _git(self.top, args)
        files = []
        for line in out.splitlines() if rc == 0 else []:
            if line.startswith(":") and "\t" in line:
                fields, path = line.split("\t", 1)
                f = fields.split()
                if path.endswith(PYTHON) and len(f) >= 5:
                    files.append((path, f[2], f[3]))
        self._read([b for _, old, new in files for b in (old, new)])
        base, head, before, after = {}, {}, {}, {}
        for path, old, new in files:
            for side, blob, prints in ((base, old, before), (head, new, after)):
                syms = self.symbols(path, blob)
                side[path] = self.cache.get(path, self.bytes[blob], blob) if syms else None
                prints.update(syms or {})
        return analyse(base, head), before, after

    def history(self, symbol, limit):
        """([change], whether the walk reached the function's start or the history's) for `symbol`,
        newest first, following it back through renames and moves."""
        tracked, path, start, changes = symbol, symbol.partition("::")[0], self.head, []
        while True:
            came_from = None
            logged = self.log(path, start)
            for n, (commit, parent, ts, old, new) in enumerate(logged):
                if self.walked >= MAX_WALK or (limit and len(changes) >= limit):
                    return changes, False
                if n % CHUNK == 0:                          # the next commits' versions of the file, read together
                    self._read([b for e in logged[n:n + CHUNK] for b in e[3:5]], ahead=True)
                self.walked += 1
                after, before = self.symbols(path, new), self.symbols(path, old)
                if after is None or before is None:
                    continue                                # a version that cannot be read: nothing said of it
                now, was = after.get(tracked), before.get(tracked)
                if now is None and was is None:
                    continue
                entry = {"commit": commit, "parent": parent or None, "time": _iso(ts)}
                if now is not None and was is not None:
                    if now["sig_hash"] != was["sig_hash"]:
                        verdict, reasons, _ = classify(now["kind"], was.get("signature"), now.get("signature"),
                                                       was["kind"])
                        changes.append(dict(entry, change="signature", symbol=tracked, was=tracked, contract=verdict,
                                            reasons=reasons))
                    continue
                found, prints_before, prints_after = self.changed(commit, parent)
                if now is not None:                         # it came here in this commit
                    ch = found.get(tracked)
                    old_name = ch.moved_from if ch is not None and ch.kind == "moved" else None
                    if old_name:
                        changes.append(dict(entry, change="moved", symbol=tracked, was=old_name, contract=ch.contract,
                                            reasons=[r for r in ch.reasons if not r.startswith("moved from ")]))
                    else:
                        old_name, kept = _paired(now, prints_before, found, "removed"), None
                        if old_name is None:
                            old_name = kept = _kept_for(tracked, found)
                        if old_name is None:
                            changes.append(dict(entry, change="added", symbol=tracked, was=None, contract=COMPATIBLE,
                                                reasons=[]))
                            return changes, True
                        rated = ({"contract": found[kept].contract, "reasons": list(found[kept].reasons)} if kept
                                 else _renamed(prints_before[old_name], now))
                        changes.append(dict(entry, change="renamed", symbol=tracked, was=old_name, **rated))
                    tracked = old_name
                    if tracked.partition("::")[0] != path:  # on in the file it came from, before this commit
                        came_from, start = tracked.partition("::")[0], parent
                        break
                    continue
                gone = [k for k, ch in found.items() if ch.kind == "moved" and ch.moved_from == tracked]
                kept = found.get(tracked)
                if gone:
                    ch = found[gone[0]]
                    changes.append(dict(entry, change="moved", symbol=gone[0], was=tracked, contract=ch.contract,
                                        reasons=[r for r in ch.reasons if not r.startswith("moved from ")]))
                elif kept is not None and kept.kind == "modified":      # renamed, its old name kept bound to it
                    alias = _KEPT.match(kept.reasons[0]) if kept.reasons else None
                    changes.append(dict(entry, change="renamed", was=tracked, contract=kept.contract,
                                        symbol=f"{path}::{alias.group(1)}" if alias else None,
                                        reasons=list(kept.reasons)))
                else:
                    new_name = _paired(was, prints_after, found, "added")
                    if new_name is not None:
                        changes.append(dict(entry, change="renamed", symbol=new_name, was=tracked,
                                            **_renamed(was, prints_after[new_name])))
                    else:
                        changes.append(dict(entry, change="removed", symbol=None, was=tracked, contract=BREAKING,
                                            reasons=[]))
            if came_from is None or not start:
                return changes, True                        # the whole history of its files is read
            path = came_from


def _kept_for(symbol, found):
    """The function renamed to `symbol` in the commit whose old name its module still binds to it
    (`old = new`), as the live map says it; None when there is none."""
    path, _, qual = symbol.partition("::")
    for k, ch in found.items():
        alias = _KEPT.match(ch.reasons[0]) if ch.kind == "modified" and ch.reasons else None
        if alias and alias.group(1) == qual and k.partition("::")[0] == path:
            return k
    return None


def _paired(entry, side, found, kind):
    """The one function or class a rename pairs with `entry`: one the commit `kind` (added, for one
    that went; removed, for one that came) with the same body and kind; None unless it is the only one."""
    if entry is None or not entry.get("body_hash"):
        return None
    same = [k for k, ch in found.items() if ch.kind == kind and side.get(k)
            and side[k].get("body_hash") == entry["body_hash"] and side[k].get("kind") == entry.get("kind")]
    return same[0] if len(same) == 1 else None


def _renamed(old, new):
    """The contract change of a rename: breaking (a call by the old name breaks), worse if its
    signature changed too."""
    verdict, reasons = BREAKING, []
    if old.get("sig_hash") != new.get("sig_hash"):
        v, reasons, _ = classify(new["kind"], old.get("signature"), new.get("signature"), old["kind"])
        verdict = worst(verdict, v)
    return {"contract": verdict, "reasons": reasons}


# ------------------------------------------------------------------------------- the words
def _p(text, limit=MAX_NAME):
    return printable(text or "?", limit)


def _who(s):
    """A session in a line: its name, agent and id, and how it made the commit."""
    if s["kind"] == "team" and s["agent"] not in ("", sessionkinds.TEAM):     # the agent a teammate's record gives
        agent = ({"git": "plain git", "other": "another agent"}.get(s["agent"]) or adapters.title(s["agent"])
                 ) + " through team sync"
    else:
        agent = {"git": "plain git", "cloud": "a cloud agent", "team": "team sync"}.get(s["kind"]) or adapters.title(
            s["agent"])
    if s["how"] == MADE:
        how = "made " + TIED.get(s["tied"], "by it")
    elif s["how"] == SQUASHED:
        how = "part of a squash merge of its branch"
    else:
        how = f"{s['how']} from its commit {s['its_commit'][:12]}"
    return f"{_p(s['name'])} ({_p(agent)}, session {_p(s['session'][:8])}), {how}"


def _task(s):
    if not (s["ticket"] or s.get("task")):
        return ""
    return "task: " + " ".join(([_p(s["ticket"], 80)] if s["ticket"] else [])
                               + ([f'"{_p(s["task"], 500)}"'] if s.get("task") else []))


def _sessions_lines(sessions, indent):
    """The lines that say who made a commit."""
    if not sessions:
        return [indent + NOT_SEEN]
    lines = []
    for s in sessions:
        lines.append(indent + _who(s))
        if _task(s):
            lines.append(indent + "  " + _task(s))
    return lines


def _on(data):
    r = data["repository"]
    return f"on {_p(r['branch'])}" if r["branch"] else "on a detached HEAD"


def _span(r):
    return str(r["start"]) if r["start"] == r["end"] else f"{r['start']}-{r['end']}"


def render(data):
    """What orch blame prints."""
    if data["of"] == "function":
        return _render_function(data)
    span = data["lines"]
    where = _p(data["path"]) + (f":{span['start']}" if span["start"] and span["start"] == span["end"] else
                                f", lines {span['start']}-{span['end']}" if span["start"] else "")
    if not data["history"]:
        return f"{where}: no commit {_on(data)} has this file yet: nothing to blame.\n"
    lines = [f"{where}, {_on(data)}:"]
    width = max((len(_span(r)) for r in data["ranges"]), default=1)
    for r in data["ranges"]:
        lines.append(f"  {_span(r):<{width}}  " + (r["commit"][:12] if r["commit"] else "not committed yet"))
    if data["limited"]:
        lines.append(f"  (the first {len(data['ranges'])} ranges: --limit)")
    if data["commits"]:
        lines.append("")
    for c in data["commits"]:
        when = f" ({_stamp(c['time'])})" if c["time"] else ""
        head = f"{c['commit'][:12]}{when}:"
        if len(c["sessions"]) > 1:
            lines += [head] + _sessions_lines(c["sessions"], "  ")
        else:
            first, *rest = _sessions_lines(c["sessions"], "  ")
            lines += [f"{head} {first.strip()}"] + rest
    return "\n".join(lines) + "\n"


def _change_words(c):
    """What a change did to the contract, in words."""
    if c["change"] == "added":
        return "added"
    if c["change"] == "signature":
        what = "signature changed"
    elif c["change"] == "moved":
        what = f"moved from {_p(c['was'])} to {_p(c['symbol'])}"
    elif c["change"] == "renamed" and c["symbol"] and c["was"]:
        what = f"renamed from {_p(c['was'])} to {_p(c['symbol'])}"
    elif c["change"] == "renamed":
        what = "renamed"
    else:
        what = "removed"
    reasons = [_p(r, 200) for r in c["reasons"]]
    return what + f" ({c['contract']}" + (f": {'; '.join(reasons)}" if reasons else "") + ")"


def _render_function(data):
    symbol = _p(data["symbol"])
    if not data["history"]:
        return f"{symbol}: this branch has no commit yet: no history.\n"
    if not data["changes"]:
        return f"{symbol}: no commit {_on(data)} that was read has it.\n"
    lines = [f"{symbol}, {_on(data)}: its contract, newest first" + ("" if data["exists"] else
                                                                    " (it is not there now)") + ":"]
    for c in data["changes"]:
        lines.append(f"  {c['commit'][:12]}  {_stamp(c['time'])}  {_change_words(c)}")
        lines += _sessions_lines(c["sessions"], "      ")
        for f in c["findings"]:
            lines.append(f"      caused: {f['strength']} {f['rule']} {_p(f['what'])}"
                         + (", still open" if f["open"] else ", resolved"))
    if not data["complete"]:
        lines.append(f"  (cut after {data['walked']} commits"
                     + (": --limit)" if data["limited"] else f": at most {MAX_WALK} are read)"))
    return "\n".join(lines) + "\n"
