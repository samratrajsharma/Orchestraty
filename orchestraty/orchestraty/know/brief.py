"""orch brief: a short summary of one branch, with its sources, for a person to paste into the
description of its pull request. It prints; it never posts anything anywhere.

``orch brief [<branch>]`` (default: the branch checked out where it runs) says, in Markdown and
under MAX_LINES lines, whatever the branch:

* who made it: its commits from its base to its tip, by the session that made each, as
  know/commits.py matches them (the commit itself, a rebased or cherry-picked copy of one, or a
  squash of a session's whole range), each session with its agent, its ticket and its task line
  (orch team task): your own sessions' lines always, a teammate's only with --with-lines; the
  commits no session made, and "no session Orchestraty saw made this branch" when none did;
* what it changes: its files, each with the commits that changed it, and each function and class
  whose code changed, with its contract as the live map rates a change and how many places in the
  repository at its base call it;
* its overlaps with the other open branches (know/branches.py), and how each was settled: the
  notes delivered and how many were acted on (the proxy orch stats uses), whether it was resolved,
  and the latest label given;
* what is still open: the open findings of its sessions, each with the number orch why takes;
* its place in the merge plan (know/mergeplan.py), as orch merge-plan orders the open branches:
  its step, the branches to merge before it, those to merge with it, and those to update after it.

Every line names its source: a finding number, a short commit id or a session id. A list longer
than a note's shows as many as a note does (MAX_ITEMS) and says how many more; --json has them
all.

A branch's base is where it leaves the default branch or, for a branch built on another open
branch, the newest commit it shares with that one, as orch review takes it. Its commits and its
changes run from that base to its tip: what the pull request holds, never a session's
uncommitted work. A branch no session worked on is briefed from git alone.

It reads the record and git and changes neither: git runs in a scratch repository, as
know/branches.py runs it, and the numbers it gives are kept where orch findings keeps them. It
shows paths, symbols, contracts, rule ids, sessions, agents, branches, commit ids, times and
counts, and the task lines said above; never a commit message, a diff, a note's text or a label's
reason.
"""
import os
import re
import time

from orch_engine.config import Config

from orchestraty import config, feedback, gitio, mergeorder, remote, sessionkinds, stats
from orchestraty.coordinator.record import Record, repo_name
from orchestraty.delivery.notes import AGENTS, MAX_ITEMS, clean, clean_reason, printable
from orchestraty.feedback import Refused
from orchestraty.know import branches, commits, mergeplan
from orchestraty.livemap import index as live_index
from orchestraty.livemap import map as livemap
from orchestraty.team import merged as merged_ladder

BRIEF_SCHEMA = 1
MAX_LINES = 40                 # the Markdown stays under this many lines, whatever the branch
MAX_COMMITS = 1000             # a branch's newest commits read
SHORT = 8                      # a commit id or a session id, as a line names it
MAX_NAME = 120
NS = 1_000_000_000
NONE = "no session Orchestraty saw made this branch"
STRENGTHS = ("strong", "medium", "weak")
STATUS = {"A": "added", "M": "modified", "D": "deleted"}
SEVERITY = {"breaking": 4, "review": 3, "compatible": 1, "none": 0}
_STATUS_TOKEN = re.compile(r"[ACDMRTUXB][0-9]{0,3}")


def collect(state, folder, branch=None, with_lines=False, now=None, numbered=True):
    """The brief of one branch as data: {"schema", "as_of", "repository", "default", "branch",
    "made_by", "unmatched", "files", "overlaps", "open", "plan", "unread"}. `branch`: its name (default:
    the one checked out in `folder`); `with_lines`: a teammate's task line too; `numbered`: the
    findings get the numbers orch findings gives (kept in the state folder); without, none, and
    nothing is written. Raises Refused for
    a folder in no repository the record has, a detached HEAD and no branch named, the default
    branch, a branch that is not there and one that cannot be read."""
    now = time.time() if now is None else now
    common_dir, current = _repository(state, folder)
    name = (branch if branch is not None else current or "").strip()
    if not name:
        raise Refused("HEAD is detached here: name the branch to brief (orch brief <branch>)")
    try:
        facts = branches.open_branches(state, common_dir)
    except (gitio.GitError, gitio.UntrustedRepositoryError, OSError) as exc:
        raise Refused(f"the branches of {repo_name(common_dir)} cannot be read: {exc}") from None
    defaults = facts["defaults"]
    if any(name in (d["name"], d["name"].split("/", 1)[-1]) for d in defaults):
        raise Refused(f"{name} is the default branch: a brief is of a branch to merge into it")
    if any(u["name"] == name for u in facts["unread"]):
        raise Refused(f"{name} cannot be read: its tip cannot be read")
    data = {"schema": BRIEF_SCHEMA, "as_of": _iso(now), "repository": facts["repository"],
            "default": defaults[0]["name"] if defaults else "", "branch": None, "made_by": [], "unmatched": [],
            "files": [], "overlaps": [], "open": [], "plan": None, "unread": []}
    record = Record(state.record, readonly=True)
    try:
        shadow = remote.Shadow(state, common_dir)
        far = shadow.path if shadow.exists() else None
        with branches._scratch(state, [common_dir] + ([far] if far else [])) as reader:   # as branches reads
            _Brief(state, record, common_dir, reader, facts, now, numbered).run(data, name, with_lines)
    finally:
        record.close()
    return data


def _repository(state, folder):
    """(the git folder of the repository holding `folder`, which the record must have, the branch
    checked out there: "" when HEAD is detached)."""
    path = os.path.abspath(folder)
    if not os.path.isdir(path):
        raise Refused(f"{path} is not a folder")
    try:
        info = gitio.worktree_info(path)
    except (gitio.GitError, gitio.UntrustedRepositoryError) as exc:
        raise Refused(str(exc)) from None
    if info is None:
        raise Refused(f"{path} is in no git repository: run it in one, or name one with --repo")
    known = False
    if os.path.exists(state.record):
        record = Record(state.record, readonly=True)
        try:
            known = record.known_repo(info["common_dir"]) is not None
        finally:
            record.close()
    if not known:
        raise Refused(f"the record has no session in {repo_name(info['common_dir'])}: it knows a repository once "
                      "an agent works in it while it is watched (orch watch)")
    return info["common_dir"], info["branch"]


class _Brief:
    """The facts of one branch's brief, read once."""

    def __init__(self, state, record, common_dir, reader, facts, now, numbered=True):
        self.state, self.record, self.common_dir, self.reader, self.facts, self.now = (
            state, record, common_dir, reader, facts, now)
        self.numbered = numbered
        self.here = branches._Reader(common_dir)              # its refs, and which commits it has
        self.top = os.path.dirname(common_dir) if os.path.basename(common_dir) == ".git" else common_dir
        self.defaults = sorted({d["commit"] for d in facts["defaults"]})
        self.repo_id = record.known_repo(common_dir)
        self.window = max(1, config.load(state)["acted_minutes"]) * 60 * NS     # acted on: as orch stats counts
        self.unread = []

    def run(self, data, name, with_lines):
        found = _find(self.facts["branches"], name)
        b = found if found is not None else self._plain(name)
        names = {x["key"]: x["name"] for x in self.facts["branches"]}
        parent = {"key": b["parent"], "name": names.get(b["parent"], b["parent"])} if b.get("parent") else None
        own = self._commits(b["tip"], b["base"]) if b["open"] else []
        data["branch"] = {"key": b["key"], "kind": b["kind"], "name": b["name"], "branch": b["branch"],
                          "open": b["open"], "tip": b["tip"], "base": b["base"], "parent": parent,
                          "commits": len(own), "size": {"files": 0, "added": 0, "removed": 0}}
        if not b["open"]:
            return
        self.unread += [u for u in b.get("unread") or [] if u.startswith("its base")]   # the rest it reads itself
        data["made_by"], data["unmatched"] = self._made_by(own, with_lines)
        data["branch"]["size"], data["files"] = self._changes(b, own)
        data["overlaps"], data["open"] = self._findings(b, names)
        data["plan"] = self._plan(b) if found is not None else None
        data["unread"] = list(dict.fromkeys(self.unread))

    def _plan(self, b):
        """The branch's place in the merge plan of the open branches, as orch merge-plan orders them:
        {"step", "steps", "after", "together", "update"}, each list of {"key", "name"}."""
        steps = mergeplan.plan(self.state, self.facts, self.now)["steps"]
        for s in steps:
            if any(x["key"] == b["key"] for x in s["branches"]):
                return {"step": s["step"], "steps": len(steps),
                        "after": [_named(x) for t in steps[:s["step"] - 1] for x in t["branches"]],
                        "together": [_named(x) for x in s["branches"] if x["key"] != b["key"]],
                        "update": [_named(u) for u in s["update"]]}
        return None

    # ------------------------------------------------------------------ the branch
    def _plain(self, name):
        """A branch the open branches do not hold: one no session worked on (briefed from git alone),
        or a session's branch that is merged by now (then not open)."""
        tip = self._tip(name)
        if not tip:
            raise Refused(f"no branch {name} in {repo_name(self.common_dir)}: name one of its branches, as git "
                          "branch lists them")
        out = {"key": "local:" + name, "kind": branches.LOCAL, "name": clean(name, 80), "branch": name, "tip": tip,
               "base": "", "parent": "", "sessions": [], "open": False, "unread": []}
        worked = any(s["branch"] == name and s["agent"] not in sessionkinds.REMOTE
                     for s in self.record.sessions(repo_id=self.repo_id))
        rc, text = self.reader.git(["rev-list", "--max-count=1", tip, "--not"] + self.defaults)
        if worked or rc != 0 or not text.strip() or self._squashed(tip):
            return out                                  # merged, or nothing of its own: nothing to brief
        out["open"] = True
        if self.defaults:
            rc, text = self.reader.git(["merge-base", tip] + self.defaults)
            out["base"] = text.strip() if rc == 0 else ""
        if not out["base"]:
            out["unread"].append("its base: it shares no commit with the default branch")
        return out

    def _tip(self, name):
        """The commit the branch `name` is at, here or as a remote's (origin/feat), "" for none: the
        ref by its exact name, never a revision (feat~1 names no branch)."""
        for ref in ("refs/heads/" + name, "refs/remotes/" + name):
            rc, text = self.here.git(["show-ref", "--verify", "--hash", ref])
            if rc == 0 and _is_oid(text.strip()):
                return text.strip()
        return ""

    def _squashed(self, tip):
        """Whether merging `tip` into a default branch would leave that branch as it is: merged by a
        squash or a rebase, as know/branches.py finds it (git 2.38 or later)."""
        if not self.defaults or not merged_ladder.merge_tree_works():
            return False
        for default in self.defaults:
            rc, tree = self.reader.git(["rev-parse", default + "^{tree}"])
            rc2, made = self.reader.git(["merge-tree", "--write-tree", "--no-messages", default, tip])
            if rc == 0 and rc2 == 0 and made.split()[:1] == [tree.strip()]:
                return True
        return False

    def _commits(self, tip, base):
        """The branch's own commits from its base to its tip, oldest first (the newest MAX_COMMITS)."""
        rc, text = self.reader.git(["rev-list", "--reverse", "--topo-order", f"--max-count={MAX_COMMITS}", tip,
                                    "--not"] + ([base] if base else []) + self.defaults)
        if rc != 0:
            self.unread.append("its commits")
            return []
        return [c for c in text.split() if _is_oid(c)]

    # ------------------------------------------------------------------ who made it
    def _made_by(self, own, with_lines):
        """([a session that made some of its commits], [the commits no session made])."""
        found = commits.sessions_of_commits(self.record, own, git_dir=self.reader.path)
        made, told, unmatched = {}, {}, []
        for c in own:
            matches = found.get(c) or []
            if not matches:
                unmatched.append(c)
            for m in matches:
                made.setdefault(m.session, []).append({"commit": c, "matched": m.matched, "shared": m.shared})
                if m.how == commits.RECORD:
                    told.setdefault(m.session, m)
        return [self._session(sid, items, with_lines, told.get(sid)) for sid, items in made.items()], unmatched

    def _session(self, sid, made, with_lines, told=None):
        s = self.record.session(sid) or {}
        if not s and told is not None:                  # a teammate's record named it, on a branch not followed here
            s = {"agent": sessionkinds.TEAM, "branch": told.branch, "people": [] if told.own else [told.person],
                 "own": told.own}
        agent = s.get("agent", "")
        team = self.record.team_session(sid) if agent == sessionkinds.TEAM else None
        named = dict(s, people=team["people"], own=bool(team["own"])) if s and team else s
        out = {"session": sid, "name": mergeorder.name(named or None, sid), "agent": agent,
               "kind": commits.kind_of(agent) if agent else "", "branch": s.get("branch") or "",
               "live": s.get("state") == "live", "agents": [], "commits": made, "ticket": ""}
        if team is not None:                            # a teammate's branch: their record says
            task = team["task"] if isinstance(team["task"], dict) else {}
            out["agents"] = sorted(str(a) for a in team.get("agents") or [])
            out["ticket"] = str(task.get("ticket") or "")
            if with_lines or team.get("own"):           # a teammate's words only when asked for
                out["line"] = str(task.get("line") or "")
        elif told is not None:
            out["agents"] = [told.agent]
        elif agent and agent not in sessionkinds.REMOTE:
            out["agents"] = [agent]
            confirmed = self.record.confirmed(sid) or {}    # your own: what you confirmed with orch team task
            out["ticket"], out["line"] = str(confirmed.get("ticket") or ""), str(confirmed.get("line") or "")
        elif agent:
            out["agents"] = [agent]
        return out

    # ------------------------------------------------------------------ what it changes
    def _changes(self, b, own):
        """(its size from base to tip, [file]): each file with its status, the commits that changed
        it, and the functions and classes in it whose code changed, with their callers at the base."""
        size = {"files": 0, "added": 0, "removed": 0}
        if not b["base"]:
            return size, []
        rc, text = self.reader.git(["diff-tree", "-r", "-z", "--numstat", "--no-renames", b["base"], b["tip"]])
        entries = [e for e in map(branches._entry, text.split("\0")) if e] if rc == 0 else None
        if entries is None:
            self.unread.append("its size")
        else:
            size = {"files": len(entries), "added": sum(a for _, a, _ in entries),
                    "removed": sum(r for _, _, r in entries)}
        view = livemap.branch_view(self.reader.path, "", b["key"], b["base"], b["tip"])
        if view.error:
            self.unread.append("its changes")
            return size, []
        by_file = self._file_commits(own)
        symbols = self._symbols(b, view)
        files = []
        for path, status in sorted(view.files.items()):
            mine = sorted((s for s in symbols if s["file"] == path), key=lambda s: s["symbol"])
            files.append({"path": path, "status": status, "commits": by_file.get(path, []), "symbols": mine})
        return size, files

    def _file_commits(self, own):
        """{path: [the branch's commits that changed it, oldest first]}: one git command."""
        if not own:
            return {}
        rc, text = self.reader.git(["diff-tree", "--stdin", "--root", "-r", "-z", "--name-status", "--no-renames"],
                                   data=("\n".join(own) + "\n").encode("ascii"))
        if rc != 0:
            self.unread.append("the commits of each file")
            return {}
        wanted, out, current = set(own), {}, None
        tokens, i = text.split("\0"), 0
        while i < len(tokens):
            token = tokens[i]
            if token in wanted:
                current = token
            elif current and _STATUS_TOKEN.fullmatch(token) and i + 1 < len(tokens):
                out.setdefault(tokens[i + 1], []).append(current)
                i += 1                                  # the path: never read as a commit id
            i += 1
        return out

    def _symbols(self, b, view):
        """The functions and classes whose code changed, each with its type and its callers: the
        places that call it or inherit it in the repository at the branch's base (None: not known)."""
        changed = list(view.symbols.values())
        if not changed:
            return []
        engine = Config(data_dir=os.path.join(self.state.root, "engine"), use_cache=True)
        # the repository's own top folder when it has the commit: the parse cache keeps that index
        sources = ([self.top] if self.top != self.common_dir and b["base"] in self.here.present([b["base"]])
                   else []) + [self.reader.path]
        graph = None
        for source in sources:
            try:
                graph = live_index.build_commit(source, b["base"], engine, frozenset(view.files))[0].graph
                break
            except Exception:                          # an untrusted folder, a commit gone, ...
                continue
        if graph is None:
            self.unread.append("its callers: the code at its base cannot be indexed")
        heads = {sym.id: sym.kind for pf in view.head.values() if pf is not None for sym in pf.symbols}
        out = []
        for c in changed:
            was = None if c.kind == "added" else (c.moved_from or c.symbol)
            out.append({"symbol": c.symbol, "kind": c.kind, "contract": c.contract, "reasons": list(c.reasons),
                        "file": c.file, "moved_from": c.moved_from or "",
                        "type": branches._kind(graph, was) or heads.get(c.symbol, ""),
                        "callers": len(branches._places(graph, was)) if graph is not None else None})
        return out

    # ------------------------------------------------------------------ findings
    def _findings(self, b, names):
        """([its overlaps with the other open branches, and how each was settled], [its open findings])."""
        mine = set(b.get("sessions") or [])
        if not mine or self.repo_id is None:
            return [], []
        theirs = {sid: x["key"] for x in self.facts["branches"] if x["key"] != b["key"] for sid in x["sessions"]}
        sessions = {s["id"]: s for s in self.record.sessions(repo_id=self.repo_id)}
        overlaps, still = [], []
        for f in self.record.findings(self.repo_id, states=None):
            if f["detail"].get("latent"):
                continue                                # as orch findings: nothing used it yet
            involved = (set(f["sessions"] or []) | {f.get("changer"), f.get("receiver")}) - {None, ""}
            if not involved & mine:
                continue
            others = {}
            for sid in sorted(involved - mine):
                if sid in theirs:
                    others.setdefault(theirs[sid], []).append(sid)
            with_ = [{"key": k, "name": names.get(k, k), "sessions": v} for k, v in sorted(others.items())]
            item = {"number": None, "key": f["key"], "rule": f["rule"], "strength": f["strength"],
                    "what": feedback.what(f), "with": with_}
            if with_:
                notes = self._notes(f, sessions)
                overlaps.append(dict(item, state=f["state"], first_seen=_iso(f["first_seen"] / NS),
                                     resolved=_iso(f["resolved"] / NS) if f["resolved"] else None, notes=notes,
                                     label=self._label(f["key"]), last_seen=f["last_seen"]))
            if f["state"] == "open":
                still.append(dict(item, last_seen=f["last_seen"]))
        overlaps.sort(key=lambda o: (_rank(o["strength"]), o["state"] != "open", -o["last_seen"], o["key"]))
        still.sort(key=lambda o: (_rank(o["strength"]), -o["last_seen"], o["key"]))
        keys = list(dict.fromkeys([o["key"] for o in overlaps] + [o["key"] for o in still]))
        try:
            numbers = feedback.number(self.state, keys, self.now) if keys and self.numbered else {}
        except OSError:                                 # a state folder that cannot keep them: keys instead
            numbers = {}
        for o in overlaps + still:
            o["number"] = numbers.get(o["key"])
            o.pop("last_seen", None)
        return overlaps, still

    def _notes(self, f, sessions):
        """{"delivered", "acted_on"}: the notes of a finding handed to their agent, and how many were
        acted on by the proxy orch stats uses."""
        window, delivered, acted = self.window, 0, 0
        for n in self.record.notes(finding_key=f["key"]):
            if n["state"] != "delivered" or n["delivered"] is None:
                continue
            delivered += 1
            edits = [dict(r) for r in self.record.db.execute(
                "SELECT ts, session_id, cwd, file_path FROM events WHERE session_id = ? AND ts >= ? AND ts <= ? "
                "AND event = 'PostToolUse' AND file_path IS NOT NULL ORDER BY id",
                (n["session_id"], n["delivered"], n["delivered"] + window))]
            acted += stats.acted_on(n, f, sessions.get(n["session_id"]), stats._edits(edits, sessions), window)
        return {"delivered": delivered, "acted_on": acted}

    def _label(self, key):
        """The latest verdict given to a finding ("" for none): never the reason, which is people's words."""
        if not self.record.has_table("labels"):
            return ""
        row = self.record.db.execute("SELECT verdict FROM labels WHERE finding_key = ? ORDER BY ts DESC, id DESC "
                                     "LIMIT 1", (key,)).fetchone()
        return row["verdict"] if row else ""


def _named(b):
    return {"key": b["key"], "name": b["name"]}


def _find(found, name):
    """The open branch `name` names: a branch here by its name, a cloud agent's or a teammate's by
    the record's name for it (origin/feat/x) or its key, else by its name on the remote (feat/x)."""
    for test in (lambda b: b["kind"] == branches.LOCAL and b["branch"] == name,
                 lambda b: b["branch"] == name or b["key"] == name,
                 lambda b: b["kind"] != branches.LOCAL and b["branch"].split("/", 1)[-1] == name):
        hits = [b for b in found if test(b)]
        if hits:
            return dict(hits[0], open=True)
    return None


# ------------------------------------------------------------------------------- Markdown
def render(data):
    """orch brief's Markdown, under MAX_LINES lines: a title, a line or two about the branch, then
    who made it, what it changes, its overlaps and what is still open, each a list cut as notes cut
    theirs."""
    b = data["branch"]
    title = [f"## Brief of {_code(b['branch'])}"]
    if not b["open"]:
        default = _code(data["default"]) if data["default"] else "the default branch"
        return "\n".join(title + [f"{_code(b['branch'])} (tip {_code(b['tip'][:SHORT])}) holds no work that is not on "
                                  f"{default} yet: there is nothing to brief."]) + "\n"
    size = b["size"]
    lines = title + [f"In {_code(data['repository']['name'])}: {_n(b['commits'], 'commit')} from its base "
                     f"{_code(b['base'][:SHORT] or 'none')} to its tip {_code(b['tip'][:SHORT])}, "
                     f"{_n(size['files'], 'file')}, +{size['added']} -{size['removed']} lines; from the record and "
                     f"git at {_when(data['as_of'])}."]
    more = []
    if b["parent"]:
        more.append(f"Built on {_code(b['parent']['name'])}: its own work starts after {_code(b['base'][:SHORT])}.")
    if data.get("plan"):
        more.append(_plan_words(data["plan"]))
    if data["unread"]:
        more.append("Not read: " + "; ".join(data["unread"]) + f" (tip {_code(b['tip'][:SHORT])}).")
    if more:
        lines.append(" ".join(more))
    lines += _section("Made by", _made_lines(data), "more sessions")
    files = sorted(data["files"], key=lambda f: (-_weight(f), f["path"]))
    lines += _section("Changes", [_file_line(f) for f in files] or ["- no file differs from its base to its tip"],
                      "more files")
    lines += _section("Overlaps with other open branches", [_overlap_line(o) for o in data["overlaps"]]
                      or ["- none: no finding with another open branch"], "more overlaps")
    lines += _section("Still open", [_open_line(o) for o in data["open"]]
                      or ["- nothing: no finding of its sessions is open"], "more open findings")
    return "\n".join(lines[:MAX_LINES - 1]) + "\n"


def _plan_words(p):
    """Its place in the merge plan, in one sentence: step 2 of 3, after `feat/a`; then update `fix/b`
    before it merges."""
    words = f"In the merge plan: step {p['step']} of {p['steps']}"
    if p["after"]:
        words += ", after " + _list(p["after"], lambda x: _code(x["name"]))
    elif p["steps"] > 1:
        words += ", first"
    if p["together"]:
        words += ", together with " + _list(p["together"], lambda x: _code(x["name"])) + " (merge them together, " \
                 "or agree first)"
    if p["update"]:
        words += "; then update " + _list(p["update"], lambda x: _code(x["name"])) + (
            " before it merges" if len(p["update"]) == 1 else " before they merge")
    return words + "."


def _section(heading, items, more):
    """A blank line, the heading and its lines: past MAX_ITEMS, as many and how many more."""
    if len(items) > MAX_ITEMS:
        items = items[:MAX_ITEMS] + [f"- and {len(items) - MAX_ITEMS} {more}"]
    return ["", f"### {heading}"] + items


def _made_lines(data):
    on = data["branch"]["branch"]
    out = [_session_line(e, on) for e in data["made_by"]]
    left = data["unmatched"]
    if left and not out:
        out.append(f"- {NONE}: {_n(len(left), 'commit')}, {_commits(left)}")
    elif left:
        out.append(f"- {_n(len(left), 'commit')} no session Orchestraty saw made: {_commits(left)}")
    return out or [f"- no commit of its own could be read (tip {_code(data['branch']['tip'][:SHORT])})"]


def _session_line(e, on):
    made = e["commits"]
    ids = _list(made, lambda c: _code(c["commit"][:SHORT]) + {"patch": " (a copy)", "range": " (a squash)"}.get(
        c["matched"], ""))
    words = [f"- session {_code(e['session'][:SHORT])}, {_who(e, on)}: {_n(len(made), 'commit')}, {ids}"]
    if e["ticket"]:
        words.append(f"ticket {_code(e['ticket'])}")
    if e.get("line"):
        words.append(f"task {_code(printable(e['line'], 200))}")
    return "; ".join(words)


def _who(e, on):
    """What a session is: a teammate's branch, a cloud agent's, or an agent here (on another branch
    than the one briefed, when it made a commit of it there)."""
    agents = ", ".join(AGENTS.get(a, clean(a, 40)) for a in e["agents"])
    if e["kind"] == sessionkinds.TEAM:
        return f"{_code(e['name'])}, a teammate's branch" + (f" ({agents})" if agents else "")
    if e["kind"] == sessionkinds.CLOUD:
        return f"the cloud agent's branch {_code(e['branch'] or e['name'])}"
    here = f"{agents or 'an agent'} here" + (", live" if e["live"] else "")
    return here + (f", on {_code(e['branch'])}" if e["branch"] and e["branch"] != on else "")


def _file_line(f):
    status = STATUS.get(f["status"], "changed")
    head = f"- {_code(f['path'])} {status}"
    if f["commits"]:
        head += f" ({_commits(f['commits'])})"
    if not f["symbols"]:
        return head
    return head + ": " + _list(sorted(f["symbols"], key=lambda s: (-SEVERITY.get(s["contract"], 0), s["symbol"])),
                               _symbol_words)


def _symbol_words(s):
    name = _code(clean(s["symbol"].split("::", 1)[-1], 80))
    if s["kind"] == "added":
        return f"{name} added"
    if s["kind"] == "removed":
        what = "removed"
    elif s["kind"] == "moved":
        what = f"moved from {_code(printable(s['moved_from'].split('::', 1)[0], MAX_NAME))}"
    else:
        what = {"breaking": "breaking change", "review": "change to review",
                "compatible": "compatible change"}.get(s["contract"], "body changed")
    if s["contract"] in ("breaking", "review") and s["reasons"]:
        what += f" ({clean_reason(s['reasons'][0])})"
    if s["callers"] is not None:
        what += f", {_n(s['callers'], 'caller') if s['callers'] else 'no caller'}"
    return f"{name} {what}"


def _overlap_line(o):
    words = f"- {_ref(o)} {o['strength']} {o['rule']}, {_code(printable(o['what'], MAX_NAME))} with {_with(o)}: "
    if o["state"] == "open":
        words += "still open"
    else:
        words += f"resolved {_when(o['resolved'])}" if o["resolved"] else "resolved"
    n = o["notes"]
    if n["delivered"]:
        words += f"; {_n(n['delivered'], 'note')} delivered, " + (
            "acted on" if n["acted_on"] == n["delivered"] == 1 else
            f"{n['acted_on']} acted on" if n["acted_on"] else "not acted on")
    if o["label"]:
        words += f"; labelled {o['label']}"
    return words


def _open_line(o):
    with_ = f" with {_with(o)}" if o["with"] else ""
    why = f"orch why {o['number']}" if o["number"] is not None else f'orch why "{o["key"]}"'
    return f"- {_ref(o)} {o['strength']} {o['rule']}, {_code(printable(o['what'], MAX_NAME))}{with_}: {_code(why)}"


def _with(o):
    return _list(o["with"], lambda w: f"{_code(w['name'])} (session " + ", ".join(
        _code(s[:SHORT]) for s in w["sessions"][:MAX_ITEMS]) + ")")


def _ref(o):
    return f"#{o['number']}" if o["number"] is not None else _code(o["key"][:MAX_NAME])


def _weight(f):
    """A file's place in the list: the strongest change of its functions first."""
    return max((SEVERITY.get(s["contract"], 0) + (4 if s["kind"] == "removed" else 0) for s in f["symbols"]),
               default=-1)


def _commits(ids):
    return _list(ids, lambda c: _code(c[:SHORT]))


def _list(items, render_one):
    """As notes list: at most MAX_ITEMS, then how many more."""
    shown = [render_one(i) for i in items[:MAX_ITEMS]]
    more = len(items) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def _rank(strength):
    return STRENGTHS.index(strength) if strength in STRENGTHS else len(STRENGTHS)


def _code(text):
    """`text` as a Markdown code span, whatever backticks or spaces it holds: no name from the
    record or git is read as markup (a link, a mention, an emphasis)."""
    text = printable(text or "?", MAX_NAME)
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text[:1] in ("`", " ") or text[-1:] in ("`", " ") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _n(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def _is_oid(text):
    return len(text) in (40, 64) and all(c in "0123456789abcdef" for c in text)


def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def _when(iso):
    """A UTC time as a line says it: 2026-12-26 16:10 UTC."""
    return iso[:10] + " " + iso[11:16] + " UTC" if iso else "?"
