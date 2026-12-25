"""``orch blame``: from a line back to the session, the agent and the task that made it.

``orch blame <file>[:<line>[-<end>]]`` runs git blame, in its porcelain form, on those lines of the
file as the working copy has it (as the current commit has it when the file is gone from there),
and tells for each commit the sessions that made it, as ``know.commits`` matches them, and how:

* ``made``: the session made the commit itself, in its worktree, or on its branch (a cloud agent's
  or a teammate's);
* ``rebased``: the session made a commit with the same change (patch id), and this copy is on its
  branch now, or its branch was merged by a rebase (``know.merges``);
* ``cherry-picked``: such a copy anywhere else;
* ``squashed``: the commit's change is the session's whole range, as a squash merge of its branch.

Each session comes with its agent, branch and kind, and its task line if it has one. A commit no
session made says "not made in a session Orchestraty saw", and a line not committed yet says so.

It reads the record and git without writing to either, and runs only local git commands; the
repository's own filter programs and hooks do not run. It never shows an author or an email (git
blame shows them to anyone who wants them), a line's content, a diff or a commit message: commit
ids, times, paths, line numbers, sessions, agents and branches only. A task line is people's
words: it comes only with ``with_lines``, which the command asks for on a terminal and for
``--with-lines``.
"""
import calendar
import os
import re
import time
from datetime import datetime

from orchestraty import adapters, gitio, mergeorder
from orchestraty.coordinator.record import Record, repo_name
from orchestraty.delivery.notes import printable
from orchestraty.feedback import Refused
from orchestraty.know import commits, merges

BLAME_SCHEMA = 1
MAX_NAME = 120
ZONE = None                     # a fixed time zone to tell times in instead of the computer's (tests)
NOT_SEEN = "not made in a session Orchestraty saw"
MADE, REBASED, CHERRY_PICKED, SQUASHED = "made", "rebased", "cherry-picked", "squashed"
TIED = {commits.REFLOG: "in its worktree", commits.EVENTS: "in a worktree it shared, the only session with events then",
        commits.SHARED: "in a worktree it shared, given to each session there", commits.BRANCH: "on its branch"}
_HEADER = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64}) (\d+) (\d+)(?: (\d+))?$")
_LINES = re.compile(r"^(.+):(\d+)(?:-(\d+))?$")
_ONLY = re.compile(r"has only (\d+) lines?")
_ZERO = re.compile(r"^0+$")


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
    """What orch blame says about `target`: lines of a file (a path, with :line or :start-end). `limit`:
    at most that many line ranges (0: all). Reads the record and git without writing."""
    here = os.path.abspath(here or os.getcwd())
    now = time.time() if now is None else now
    if limit < 0:
        raise Refused("--limit takes 0 (all) or more")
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

# ------------------------------------------------------------------------------- the words
def _p(text, limit=MAX_NAME):
    return printable(text or "?", limit)


def _who(s):
    """A session in a line: its name, agent and id, and how it made the commit."""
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
