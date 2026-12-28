"""``orch why``: the evidence behind a finding, from facts the record already holds.

``orch why <finding>`` (a number ``orch findings`` gave in the last 24 hours, or a key) explains one
finding in seven parts, in this order:

1. what was found: its rule and what the rule means, its strength, and why it has that strength
   (latent, weak, a TypeScript heuristic, a teammate's record);
2. the change: the function, the kind of change, the reasons the engine gave (those the uses run
   into, judged by how each call passes its arguments), and where it moved, if it did;
3. the sessions: the one that made the change and the one it affects (or both), each with its
   agent, its branch (named as merge order names it), its kind (here, a cloud agent's, a
   teammate's), whether it is live, what it declared or claimed it would change, and its task
   line if it has one;
4. where they meet: each call site as file:line, a reference only, never the code;
5. what happened since: first seen, each note written, delivered (taken) or withdrawn and for which
   session, seen again, resolved, the together check's latest result for the pair, and the labels
   given;
6. what would settle it, in one line: update these calls, or merge one branch first (in merge
   order's words);
7. how to label it, as ``orch label`` takes it.

``orch why`` with no argument does the same, a short paragraph each, for the newest open findings of
the repository it runs in: at most five, by when each was first seen, leaving out the latent ones as
``orch findings`` does. Each finding shown gets its short number, as ``orch findings`` gives them.

It reads the record without ever writing to it, and the together check's results beside it. A task
line and the reason a label was given are people's words: they come only with ``with_lines``, which
the command asks for on a terminal and for ``--with-lines``. Never the code, a diff, a note's text, a
command or its output.
"""
import calendar
import json
import os
import time

from orchestraty import feedback, gitio, mergeorder, sessionkinds, together as checking
from orchestraty.coordinator.record import Record, repo_key, repo_name
from orchestraty.delivery.notes import AGENTS, both_forms, printable
from orchestraty.know import merges

WHY_SCHEMA = 1
MAX_SHOWN = 5                      # orch why with no argument: the newest open findings, at most this many
MAX_SITES = 3                      # call sites a short paragraph names
NS = 1_000_000_000
Refused = feedback.Refused

# What each rule finds: its name and what it means, worded from the rules row of the module table
# in README.md. Every rule the rules can give has one (a test reads them from rules/overlap.py).
RULES = {
    "O1": ("the same file", "both sessions changed the same file"),
    "O2": ("the same function", "both sessions changed the same function or class"),
    "O3": ("a breaking change used in a file another session is changing",
           "one session made a breaking change to a function or class, and a file another session is changing "
           "uses it"),
    "O4": ("a removed function still used there",
           "one session removed (or renamed) a function or class, and a file another session is changing still "
           "uses it"),
    "O5": ("an HTTP route both changed",
           "both sessions changed the same HTTP route, its method and path: each added it, removed it, or changed "
           "its method or path"),
    "O6": ("callers left behind",
           "one session made a breaking change to a function or class, and callers of it that no session has "
           "updated are left behind"),
    "O7": ("declared work overlaps",
           "the work two sessions declared (the MCP tool declare) or claimed (orch claim) overlaps: a path covers "
           "the files below it, and two functions overlap only when they are the same"),
    "W1": ("the same worktree", "two sessions with hooks work in the same worktree, whichever subfolder each "
                                "started in"),
    "S1": ("the branch it builds on changed a contract it uses",
           "the branch a session builds on (its base is on that open branch) moved on past what the session's copy "
           "holds, and changed the contract of a function the session's changes use, or one it changes too"),
    "S2": ("a branch builds on it", "another session's base is on this session's open branch: it builds on that "
                                    "work"),
}

KINDS = {sessionkinds.CLOUD: "cloud", sessionkinds.TEAM: "team"}          # any other agent: a session here
ROLES = {"changer": "made the change", "receiver": "is affected", "both": ""}
NOTE_KINDS = {"edit": "before its next edit of the file", "next": "with its next step",
              "stop": "at the end of its turn", "wake": "to wake it while it waits for its user"}
STATUS = {"A": "added", "M": "modified", "D": "deleted"}
TOGETHER = {"passes together": "they pass together", "fails together": "each passes alone; together it fails",
            "fails alone": "it already fails alone", "timed out": "together, it did not finish in time"}


def strength_why(f, names=None):
    """Why the finding has its strength: one or two sentences in the rules' own terms (the second
    says why a finding is latent). `names`: {session id: name}, for the session a latent one waits on."""
    d, rule, strength = f["detail"], f["rule"], f["strength"]
    names = names or {}
    if rule == "O1":
        why = ("weak: two sessions changing one file may never meet in it; O1 is shown in orch status and makes no "
               "note")
    elif rule in ("O3", "O4") and d.get("heuristic"):
        why = ("medium, never strong, for TypeScript: a use is a file that imports it and names it, which is all the "
               "evidence there is, and calls are not resolved (a heuristic)")
    elif rule in ("O3", "O4") and d.get("evidence") == "record":
        why = "medium: only the teammate's record says what changed; the commits of their branch here do not show it"
    elif rule in ("O3", "O4") and strength == "strong":
        why = ("strong: each use comes from the engine's resolved calls and inheritance, never from a name alone, and "
               "counts only because the change can break it, judged by how each call passes its arguments")
    elif rule == "O6" and strength == "strong":
        why = ("strong: the callers come from the engine's resolved calls in the base commit, and count only when the "
               "change can break them, judged by how each call passes its arguments; a caller a session has updated "
               "so that it no longer breaks does not count")
    elif rule == "O5" and strength == "strong":
        why = ("strong: only a route the engine is sure of counts, on both sides: every part of its path a literal, "
               "and its app known")
    elif rule == "O2":
        why = ("medium: both changed it on lines git would not merge without a conflict, or that could not be "
               "compared; whether the two changes work together is not judged from the code")
    elif rule == "O7":
        why = "medium: it compares what each session said it will change, not what it changed"
    elif rule == "W1":
        why = ("medium: in one folder, either session can overwrite or switch the other's uncommitted work, and what "
               "each did cannot be told apart")
    elif rule == "S1":
        why = ("medium: the change is read from the commits of the branch it builds on that its copy lacks, and counts "
               "only for a function its changes use or change too; where another rule gives the pair a finding on "
               "that function, that one says it instead")
    elif rule == "S2":
        why = "weak: it says only that a branch builds on this one; S2 is shown in orch status and makes no note"
    else:
        why = strength
    out = [why]
    if d.get("latent"):
        who = names.get(f["receiver"]) or "the other session"
        out.append(f"latent: {who} is not changing {f['file']}, which uses it: not listed as an overlap, but it is "
                   "told before its first edit of that file")
    return out


# ------------------------------------------------------------------------------- what to explain
def project_here(state, here):
    """(common folder, name) of the project holding the folder `here`: its git repository, else
    the folder project the record has that holds it. Refuses outside both."""
    here = os.path.abspath(here or os.getcwd())
    try:
        info = gitio.worktree_info(here)
    except (gitio.GitError, gitio.UntrustedRepositoryError):
        info = None
    if info:
        return info["common_dir"], repo_name(info["common_dir"])
    best = None
    if os.path.exists(state.record):
        record = Record(state.record, readonly=True)
        try:
            repos = record.repos()
        finally:
            record.close()
        inside = os.path.normcase(os.path.normpath(here))
        for r in repos:                                     # a folder project: the record keeps its folder
            folder = os.path.normcase(os.path.normpath(r["common_dir"]))
            if (inside == folder or inside.startswith(folder.rstrip(os.sep) + os.sep)) and (
                    best is None or len(folder) > len(os.path.normpath(best["common_dir"]))):
                best = r
    if best is None:
        raise Refused(f"{here} is in no repository or folder project the record has: run it in one, or give a "
                      "finding's number or key")
    return best["common_dir"], best["name"]


def collect(state, ref=None, here=None, now=None, with_lines=False):
    """What orch why says, as data: {"schema", "as_of", "asked", "repository", "findings"}.

    With `ref` (a number orch findings gave in the last 24 hours, or a key), that finding; an
    unknown one is refused as orch label refuses it (Refused). Without, the newest open findings
    of the project holding the folder `here`, at most MAX_SHOWN. `with_lines`: people's words too
    (task lines, and the reasons labels were given). Reads the record without writing to it."""
    now = time.time() if now is None else now
    asked = str(ref).strip() if ref is not None and str(ref).strip() else None
    data = {"schema": WHY_SCHEMA, "as_of": _iso(int(now * NS)), "asked": asked, "repository": None, "findings": []}
    rows, project = ([feedback.target(state, asked, now)], None) if asked else (None, project_here(state, here))
    if project is not None:
        data["repository"] = {"name": project[1], "common_dir": project[0]}
    if not os.path.exists(state.record):
        return data
    record = Record(state.record, readonly=True)
    try:
        if rows is None:
            rid = record.known_repo(project[0])
            rows = _newest_open(record, rid) if rid is not None else []
        numbers = _numbers(state, [f["key"] for f in rows], now)
        facts = _Facts(record, state, now, with_lines, numbers)
        facts.load(rows)
        data["findings"] = [facts.explain(f) for f in rows]
        if asked and rows:
            repo = facts.repos.get(rows[0]["repo_id"]) or {}
            data["repository"] = {"name": repo.get("name", ""), "common_dir": repo.get("common_dir", "")}
    finally:
        record.close()
    return data


def for_agent(state, f, clean, now=None):
    """One finding (a row of the record) as orch why explains it, for an agent (the MCP tool why):
    explained from `clean(f)`, the finding with its names cleaned as notes clean them, so every
    sentence is made of cleaned names; with no task line and no label's words; and with no number,
    so nothing is written. Reads the record without writing to it."""
    now = time.time() if now is None else now
    record = Record(state.record, readonly=True)
    try:
        facts = _Facts(record, state, now, False, {})
        facts.load([f])
        out = facts.explain(clean(f))
    finally:
        record.close()
    out.pop("label_with", None)                     # labelling is the user's, never an agent's
    return out


def agent_text(e):
    """The text of one finding for an agent: orch why's, without how to label it."""
    return "\n".join(printable(line) for line in _full(e, label=False)) + "\n"


def _numbers(state, keys, now):
    """{key: short number}, as orch findings gives them; none when the state folder cannot keep them."""
    try:
        return feedback.number(state, keys, now) if keys else {}
    except OSError:
        return {}


def _finding_row(row):
    d = dict(row)
    d["sessions"], d["detail"] = json.loads(d["sessions"]), json.loads(d["detail"])
    return d


def _newest_open(record, repo_id, limit=MAX_SHOWN):
    """The open findings of one repository that are not latent, the most recently first seen first.
    Only the keys are sorted; each finding is read whole once its turn comes."""
    out = []
    keys = [r[0] for r in record.db.execute("SELECT key FROM findings WHERE repo_id = ? AND state = 'open' "
                                            "ORDER BY first_seen DESC, key", (repo_id,))]
    for key in keys:
        f = record.finding(key)
        if f is not None and not f["detail"].get("latent"):
            out.append(f)
            if len(out) == limit:
                break
    return out


def explain(state, key, now=None):
    """One finding, by its key, as orch why explains it, for orch ui's Why section: with no task
    line and no label's reason (people's words), and with no number, so nothing is written. None
    when the record has no such finding, or there is no record. Reads it without writing to it."""
    now = time.time() if now is None else now
    if not isinstance(key, str) or not key or not os.path.exists(state.record):
        return None
    record = Record(state.record, readonly=True)
    try:
        f = record.finding(key)
        if f is None:
            return None
        facts = _Facts(record, state, now, False, {})
        facts.load([f])
        return facts.explain(f)
    finally:
        record.close()


# ------------------------------------------------------------------------------- the facts
class _Facts:
    """What the explanations read from the record, each row once."""

    def __init__(self, record, state, now, with_lines, numbers):
        self.record, self.state, self.now, self.lines, self.numbers = record, state, now, with_lines, numbers
        self.repos = {r["id"]: r for r in record.repos()}
        self._tables, self._rows, self._copies, self._checks, self._merged = {}, {}, {}, None, None
        self.changes, self.notes, self.labels, self.back = {}, {}, {}, {}

    def has(self, table):
        if table not in self._tables:
            self._tables[table] = self.record.has_table(table)
        return self._tables[table]

    def load(self, rows):
        """The change log, the notes and the labels of these findings, each table read once, and for
        each open O3 or O4 the first open one the other way round (for merge order)."""
        keys = [f["key"] for f in rows]
        self.changes = {k: [] for k in keys}
        self.labels = {k: [] for k in keys}
        if not keys:
            return
        marks = ",".join("?" * len(keys))
        if self.has("changes"):                     # not indexed by finding: one pass over the log
            for r in self.record.db.execute(f"SELECT * FROM changes WHERE finding_key IN ({marks}) ORDER BY id", keys):
                self.changes[r["finding_key"]].append(dict(r))
        for r in self.record.db.execute(f"SELECT * FROM notes WHERE finding_key IN ({marks}) ORDER BY id", keys):
            self.notes[r["id"]] = dict(r)
        if self.has("labels"):
            for r in self.record.db.execute(f"SELECT * FROM labels WHERE finding_key IN ({marks}) ORDER BY ts, id",
                                            keys):
                self.labels[r["finding_key"]].append(dict(r))
        wanted = {(f["repo_id"], f["receiver"], f["changer"]) for f in rows if f["rule"] in ("O3", "O4")
                  and f["state"] == "open" and not f["detail"].get("latent")}
        if wanted:
            repos, changers = sorted({w[0] for w in wanted}), sorted({w[1] for w in wanted})
            for r in self.record.db.execute(
                    "SELECT * FROM findings WHERE repo_id IN (%s) AND state = 'open' AND rule IN ('O3', 'O4') AND "
                    "changer IN (%s) ORDER BY key" % (",".join("?" * len(repos)), ",".join("?" * len(changers))),
                    repos + changers):
                pair = (r["repo_id"], r["changer"], r["receiver"])
                if pair in wanted and pair not in self.back:
                    found = _finding_row(r)
                    if not found["detail"].get("latent"):
                        self.back[pair] = found

    def rows(self, sid):
        """(the session's row or None, its team_sessions row for a teammate's branch or None)."""
        if sid not in self._rows:
            s = self.record.session(sid) if sid else None
            team = self.record.team_session(sid) if s and s["agent"] == sessionkinds.TEAM else None
            self._rows[sid] = (s, team)
        return self._rows[sid]

    def merged(self, sid):
        """Whether the record has the branch this session is on merged into the default branch."""
        if self._merged is None:
            self._merged = {key for key, got in merges.recorded(self.record).items() if merges.MERGED in got}
        s, _ = self.rows(sid)
        return bool(s) and (sid, s["branch"] or "") in self._merged

    def named(self, sid):
        """The session row as merge order names it: a teammate's branch with who works on it."""
        s, team = self.rows(sid)
        return dict(s, people=team["people"], own=bool(team["own"])) if s and team else s

    def copy(self, sid):
        """({path: status}, [unattributed], [symbol dicts]): what the session changed, as the record has it now."""
        if sid not in self._copies:
            self._copies[sid] = self.record.changes(sid) if sid else ({}, [], [])
        return self._copies[sid]

    # one finding
    def explain(self, f):
        d, rule = f["detail"], f["rule"]
        rule_name, means = RULES.get(rule, (rule, ""))
        people = _people(f)
        sessions = [self.session(sid, role, f) for sid, role in people]
        names = {s["id"]: s["name"] for s in sessions}
        number = self.numbers.get(f["key"])
        out = {"number": number, "key": f["key"], "repository": (self.repos.get(f["repo_id"]) or {}).get("name", ""),
               "rule": rule, "rule_name": rule_name, "rule_means": means, "symbol": f["symbol"], "file": f["file"],
               "strength": f["strength"],
               "strength_why": strength_why(f, names), "latent": bool(d.get("latent")),
               "heuristic": bool(d.get("heuristic")), "state": f["state"], "what": feedback.what(f),
               "change": self.change(f), "sessions": sessions, "where": self.where(f),
               "first_seen": _iso(f["first_seen"]), "last_seen": _iso(f["last_seen"]),
               "resolved": _iso(f["resolved"]) if f["resolved"] else None, "history": self.history(f)}
        out["settle"] = self.settle(f, names)
        ref = str(number) if number is not None else '"' + f["key"] + '"'
        out["label_with"] = f'orch label {ref} real|harmless|false [--why "..."]'
        return out

    def session(self, sid, role, f):
        s, team = self.rows(sid)
        agent = s["agent"] if s else ""
        kind = KINDS.get(agent, "here")
        since = f["first_seen"]
        until = int(self.now * NS) if f["state"] == "open" else (f["resolved"] or f["last_seen"])
        out = {"id": sid, "role": role, "agent": agent, "branch": s["branch"] if s else "",
               "name": mergeorder.name(self.named(sid), sid), "kind": kind, "live": bool(s) and s["state"] == "live",
               "worktree": s["worktree"] if s and kind == "here" else "",
               "declared": self.declared(sid, since, until) if kind != "team" else [],
               "claimed": self.claimed(sid, kind, since, until), "ticket": ""}
        line = ""
        if team is not None:
            task = team["task"] if isinstance(team["task"], dict) else {}
            out["agents"] = [str(a) for a in team.get("agents") or []]
            out["ticket"], line = str(task.get("ticket") or ""), str(task.get("line") or "")
        elif kind == "here":
            confirmed = self.record.confirmed(sid)          # what its user confirmed with orch team task
            if confirmed:
                out["ticket"], line = confirmed["ticket"], confirmed["line"]
        if self.lines:
            out["task"] = line
        return out

    def declared(self, sid, since, until):
        """What a session here declared it would change (the MCP tool declare), while the finding held."""
        if not self.has("declarations"):
            return []
        out = []
        for r in self.record.db.execute("SELECT * FROM declarations WHERE session_id = ? AND ts <= ? AND expires > ? "
                                        "ORDER BY ts, id", (sid, until, since)):
            item = {"paths": json.loads(r["paths"]), "symbols": json.loads(r["symbols"]), "since": _iso(r["ts"]),
                    "until": _iso(r["expires"])}
            if self.lines:
                item["task"] = r["task"]
            out.append(item)
        return out

    def claimed(self, sid, kind, since, until):
        """What a session claimed (orch claim), or a teammate's record shares that they claimed (it only
        informs here), while the finding held."""
        out = []
        if kind == "team":
            if self.has("team_planned"):
                for r in self.record.db.execute("SELECT * FROM team_planned WHERE session_id = ? AND since <= ? AND "
                                                "until > ? ORDER BY id", (sid, until, since)):
                    out.append({"kind": r["kind"], "target": r["target"], "file": r["file"], "hard": bool(r["hard"]),
                                "since": _iso(r["since"]), "until": _iso(r["until"]), "ended": None, "informs": True})
        elif self.has("claims"):
            for r in self.record.db.execute("SELECT * FROM claims WHERE session_id = ? AND ts <= ? AND "
                                            "MIN(expires, COALESCE(ended, expires)) > ? ORDER BY ts, id",
                                            (sid, until, since)):
                out.append({"kind": r["kind"], "target": r["target"], "file": r["file"], "hard": bool(r["hard"]),
                            "since": _iso(r["ts"]), "until": _iso(r["expires"]),
                            "ended": _iso(r["ended"]) if r["ended"] is not None else None, "informs": False})
        return out

    def change(self, f):
        """The change the finding is about. A field that does not apply to its rule is empty."""
        d, rule = f["detail"], f["rule"]
        out = {"symbol": "", "file": f["file"], "kind": "", "contract": "", "reasons": [], "moved_to": "",
               "route": "", "worktree": "", "by": [], "commits": []}
        if rule in ("O3", "O4", "O6"):
            sym = d.get("symbol") or f["symbol"]
            mine = _entry(self.copy(f["changer"])[2], sym) or {}
            moved = d.get("moved_to") or (mine.get("symbol", "") if mine.get("moved_from") == sym else "")
            out.update(symbol=sym, file=sym.split("::", 1)[0], kind=d.get("kind") or mine.get("kind", ""),
                       contract=mine.get("contract", ""), reasons=[str(r) for r in d.get("reasons") or []],
                       moved_to=moved if moved != sym else "")
        elif rule == "O2":
            out["symbol"] = f["symbol"]
            kinds = d.get("kinds") or {}
            for sid in f["sessions"]:
                mine = _entry(self.copy(sid)[2], f["symbol"]) or {}
                moved = mine.get("symbol", "") if mine.get("moved_from") == f["symbol"] else ""
                out["by"].append(_by(sid, kind=kinds.get(sid) or mine.get("kind", ""),
                                     contract=mine.get("contract", ""),
                                     reasons=[str(r) for r in mine.get("reasons") or []], moved_to=moved))
        elif rule == "O5":
            out.update(symbol=f["symbol"], route=f"{d.get('method', '')} {d.get('path', '')}".strip())
            for sid in f["sessions"]:
                c = (d.get("changes") or {}).get(sid) or {}
                out["by"].append(_by(sid, kind=str(c.get("kind", "")), route_from=str(c.get("from", "")),
                                     route_to=str(c.get("to", ""))))
        elif rule == "O1":
            for sid in f["sessions"]:
                files, unattributed, _ = self.copy(sid)
                status = STATUS.get(files.get(f["file"], ""), "changed" if f["file"] in unattributed else "")
                out["by"].append(_by(sid, kind=status))
        elif rule == "O7":
            out["symbol"] = f["symbol"]
            how = d.get("how") or {}
            named = d.get("named") if isinstance(d.get("named"), dict) else {}
            for sid in f["sessions"]:
                item = named.get(sid) or {}
                out["by"].append(_by(sid, kind=str(how.get(sid, "")),
                                     named=str(item.get("symbol") or item.get("path") or "")))
        elif rule == "W1":
            out.update(file="", worktree=str(d.get("worktree", "")))
        elif rule == "S1":
            sym = d.get("symbol") or f["symbol"]
            out.update(symbol=sym, file=sym.split("::", 1)[0], kind=str(d.get("kind", "")),
                       contract=str(d.get("contract", "")), reasons=[str(r) for r in d.get("reasons") or []],
                       moved_to=str(d.get("moved_to") or ""), commits=[str(c) for c in d.get("commits") or []])
        return out

    def where(self, f):
        """Where the sessions meet: each call site or other place as file and line, never the code."""
        d, rule, out = f["detail"], f["rule"], []

        def add(what, file, lines, inside="", session=""):
            shown = [n for n in lines or [] if isinstance(n, int) and not isinstance(n, bool)]
            for n in shown or [None]:
                out.append({"what": what, "file": str(file), "line": n, "in": str(inside), "session": session})
        if rule in ("O3", "O4"):
            for u in d.get("uses") or []:
                file, _, inside = str(u.get("symbol") or "").partition("::")
                add("use" if inside else "import", file or f["file"], u.get("lines"), inside, f["receiver"])
        elif rule == "O6":
            for c in d.get("left") or []:
                file, _, inside = str(c.get("symbol") or "").partition("::")
                add("caller", c.get("file") or file, c.get("lines"), inside)
        elif rule == "O2":
            for sid in f["sessions"]:
                mine = _entry(self.copy(sid)[2], f["symbol"])
                if mine:
                    add("definition", mine.get("file", ""), (mine.get("lines") or [])[:1],
                        mine["symbol"].split("::", 1)[-1], sid)
            if not out:
                add("definition", f["file"], [], f["symbol"].split("::", 1)[-1])
        elif rule == "O5":
            for sid in f["sessions"]:
                c = (d.get("changes") or {}).get(sid)
                if c:
                    add("route", c.get("file") or f["file"], [c.get("line")],
                        str(c.get("handler") or "").split("::", 1)[-1], sid)
        elif rule == "O1":
            add("file", f["file"], [])
        elif rule == "O7":
            add("item", f["file"], [], f["symbol"].split("::", 1)[-1] if f["symbol"] else "")
            named = d.get("named") if isinstance(d.get("named"), dict) else {}
            for sid, item in sorted(named.items()):            # a broader item one of them named
                if isinstance(item, dict):
                    add("item", item.get("path", ""), [], str(item.get("symbol") or "").split("::", 1)[-1] if
                        item.get("symbol") else "", sid)
        elif rule == "W1":
            add("folder", d.get("worktree", ""), [])
        elif rule == "S1":
            for u in d.get("uses") or []:
                file, _, inside = str(u.get("symbol") or "").partition("::")
                add("use", file, u.get("lines"), inside, f["receiver"])
            if not out:
                add("definition", f["file"], [], f["symbol"].split("::", 1)[-1], f["receiver"])
        return out

    def history(self, f):
        """What happened to the finding since it was first seen, in time order."""
        key, out = f["key"], []
        notes = {i: n for i, n in self.notes.items() if n["finding_key"] == key}
        if self.has("changes"):
            for c in self.changes.get(key, []):
                kind = c["kind"]
                if kind in ("finding_opened", "finding_resolved"):
                    out.append((c["ts"], {"event": kind}))
                elif kind in ("note_written", "note_delivered", "note_withdrawn"):
                    n = notes.get(c["ref"]) or {}
                    if kind == "note_delivered" and n.get("delivered") is None:
                        continue                           # counted as heard through another copy, as orch events
                    out.append((c["ts"], {"event": kind, "session": c["session_id"], "note": c["ref"],
                                          "note_kind": n.get("kind", "")}))
        else:                                              # a record from before the change log: its rows
            if f["resolved"]:
                out.append((f["resolved"], {"event": "finding_resolved"}))
            for n in notes.values():
                for kind, ts in (("note_written", n["written"]), ("note_delivered", n["delivered"])):
                    if ts is not None:
                        out.append((ts, {"event": kind, "session": n["session_id"], "note": n["id"],
                                         "note_kind": n["kind"]}))
        if not any(e["event"] == "finding_opened" for _, e in out):
            out.insert(0, (f["first_seen"], {"event": "finding_opened"}))
        result = self.together(f) if len(f["sessions"]) == 2 else None
        if result is not None and _ns(result.get("at")):
            out.append((_ns(result.get("at")), {"event": "together_checked", "result": str(result.get("result", "")),
                                                "conflicts": [str(p) for p in result.get("conflicts") or []]}))
        for lab in self.labels.get(key, []):
            item = {"event": "labelled", "verdict": lab["verdict"]}
            if self.lines:
                item["why"] = lab["why"]
            out.append((lab["ts"], item))
        out.sort(key=lambda e: e[0])                       # stable: the log's order where times are equal
        seen, events = 0, []
        for ts, e in out:
            if e["event"] == "finding_opened":
                e["again"], seen = seen > 0, seen + 1
            events.append(dict({"time": _iso(ts)}, **e))
        return events

    def together(self, f):
        """The together check's latest result for the finding's pair of sessions, or None."""
        if self._checks is None:
            self._checks = {}
            for r in checking.results(self.state):       # oldest first: the latest for a pair wins
                if isinstance(r.get("repo"), str) and isinstance(r.get("sessions"), list):
                    self._checks[(repo_key(r["repo"]), frozenset(map(str, r["sessions"])))] = r
        repo = self.repos.get(f["repo_id"])
        return self._checks.get((repo["key"], frozenset(f["sessions"]))) if repo else None

    def settle(self, f, names):
        """What would settle the finding, in one line."""
        d, rule = f["detail"], f["rule"]
        if f["state"] != "open":
            return "Nothing: it no longer holds."
        if rule in ("O3", "O4"):
            uses = "these calls" if rule == "O3" else "these uses"
            if d.get("latent"):
                who = names.get(f["receiver"], "that session")
                return (f"Nothing until {who} edits {f['file']}: it is told before its first edit there, and "
                        f"updating {uses} settles it.")
            hint = both_forms([str(r) for r in d.get("reasons") or []]) if rule == "O3" else None
            head = f"Update {uses} in {f['file']}" + (f" ({hint})" if hint else "") + "."
            if self.merged(f["changer"]):                # merge order has nothing to say of it now
                return (f"{head} {names.get(f['changer'], 'The branch that changed it')} is merged already: "
                        f"{names.get(f['receiver'], 'the other branch')} needs this before it merges.")
            line = self.merge_line(f)
            return f"{head} Or {line}" if line else head
        if rule == "O6":
            return "Update these callers, or say why they need no change."
        what = _function(f["symbol"]) if f["symbol"] else f["file"]
        if rule == "O2":
            return f"Agree on one version of {what} before either is merged."
        if rule == "O5":
            return "Agree on the route's method and path before either is merged."
        if rule == "O7":
            return f"Agree on who changes {what} before either goes on."
        if rule == "W1":
            return "Give one of the two a worktree of its own (git worktree add <folder> -b <branch>)."
        if rule == "S1":
            child, parent = names.get(f["receiver"], "the session"), names.get(f["changer"], "the branch it builds on")
            check = "these uses" if d.get("uses") else "its change of it"
            return f"Update {child} from {parent}: merge that branch into it, or rebase onto it, then check {check}."
        if rule == "S2":
            return ("Nothing for this alone: it is weak and makes no note. Merge this branch before the one that builds "
                    "on it, which then updates from it.")
        if rule == "O1":
            return ("Nothing for this alone: it is weak and makes no note; if the changes meet in a function or a use, "
                    "a stronger finding says so.")
        return ""

    def merge_line(self, f):
        """Merge order's line for this finding: its changer first, or, when the other session's change
        is used the other way round too (an open O3 or O4 that is not latent), that the two depend on
        each other. Named by this finding and the first of those, so the line stays one line."""
        a, b = f["changer"], f["receiver"]
        back = self.back.get((f["repo_id"], b, a))
        advice = mergeorder.advise([f] + ([back] if back else []),
                                   {sid: self.named(sid) for sid in (a, b) if self.named(sid)})
        return advice[0]["line"] if advice else ""


def _people(f):
    """[(session id, role)]: who made the change and who it affects, or the two it is about."""
    if f["rule"] in ("O3", "O4"):
        return [(f["changer"], "changer"), (f["receiver"], "receiver")]
    if f["rule"] == "O6":
        return [(f["changer"], "changer")]
    return [(sid, "both") for sid in f["sessions"]]


def _entry(symbols, symbol):
    """A session's change of `symbol` as the base commit has it: under that name, or moved from it."""
    for s in symbols:
        if s.get("symbol") == symbol or s.get("moved_from") == symbol:
            return s
    return None


def _by(sid, kind="", contract="", reasons=(), moved_to="", route_from="", route_to="", named=""):
    return {"session": sid, "kind": kind, "contract": contract, "reasons": list(reasons), "moved_to": moved_to,
            "from": route_from, "to": route_to, "named": named}


def _function(symbol):
    file, _, name = str(symbol).partition("::")
    return f"{name} in {file}" if name else file


def _iso(ns):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ns / NS))


def _ns(iso):
    """Nanoseconds since the epoch of a UTC time as the together check writes it; 0 when it is not one."""
    try:
        return calendar.timegm(time.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ")) * NS
    except (ValueError, OverflowError):
        return 0


def _local(iso):
    return time.strftime("%m-%d %H:%M", time.localtime(_ns(iso) / NS))


# ------------------------------------------------------------------------------- the text
def render(data):
    """The text of orch why: one finding in full when one was asked for, else a short paragraph each."""
    if not data["findings"]:
        where = (data.get("repository") or {}).get("name") or "this repository"
        return (f"No open findings in {where}. orch findings --all lists the resolved and latent ones too, and "
                "orch why <number> explains one.\n")
    if data["asked"]:
        lines = _full(data["findings"][0])
    else:
        lines = []
        for e in data["findings"]:
            lines += [_short(e), ""]
        lines.append("orch why <number> says all of one: the change, the sessions, where they meet and what happened "
                     "since.")
    return "\n".join(printable(line) for line in lines) + "\n"


def _sentence(text):
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")


def _full(e, label=True):
    names = {s["id"]: s["name"] for s in e["sessions"]}
    n = f"#{e['number']}  " if e["number"] is not None else ""
    lines = [f"{n}{e['rule']} {e['strength']}, {e['state']}{', latent' if e['latent'] else ''}: {e['what']}", "",
             "What was found", f"  {e['rule']}, {e['rule_name']}: {e['rule_means']}."]
    lines += ["  " + _sentence(w) for w in e["strength_why"]]
    lines += ["The change"] + ["  " + line for line in _change_lines(e, names)]
    lines.append("The sessions")
    for s in e["sessions"]:
        lines += _session_lines(s)
    lines.append("Where they meet")
    lines += ["  " + _site(w, names) for w in e["where"]] or ["  nowhere the record names"]
    lines.append("What happened since")
    lines += [f"  {_local(h['time'])}  {_event(h, names, e)}" for h in e["history"]]
    lines.append(f"  still holds, last seen {_local(e['last_seen'])}" if e["state"] == "open" else "  no longer holds")
    lines += ["What would settle it", "  " + e["settle"]]
    if label:
        lines += ["How to label it", "  " + e["label_with"]]
    return lines


def _reasons_text(reasons):
    return "; ".join(reasons)


def _change_lines(e, names):
    c, rule = e["change"], e["rule"]
    if rule in ("O3", "O4", "O6"):
        what = _function(c["symbol"])
        kind = c["kind"] or "changed"
        contract = f", its contract {c['contract']}" if c["contract"] else ""
        lines = [f"{what}: {kind}{contract}" + (f" ({_reasons_text(c['reasons'])})." if c["reasons"] else ".")]
        if c["reasons"]:
            lines.append("The reasons are those the uses run into, judged by how each call passes its arguments.")
        if c["moved_to"]:
            lines.append(f"It moved to {_function(c['moved_to'])}.")
        return lines
    if rule == "O2":
        lines = [f"{_function(c['symbol'])}, changed by both:"]
        for b in c["by"]:
            said = b["kind"] or "changed"
            said += f", its contract {b['contract']}" if b["contract"] and b["contract"] != "none" else ""
            said += f" ({_reasons_text(b['reasons'])})" if b["reasons"] else ""
            said += f"; it moved to {_function(b['moved_to'])}" if b["moved_to"] else ""
            lines.append(f"  {names.get(b['session'], b['session'][:8])}: {said}")
        return lines
    if rule == "O5":
        lines = [f"the route {c['route']}, handled by {_function(c['symbol'])}:"]
        for b in c["by"]:
            said = b["kind"] or "changed"
            said += f" from {b['from']}" if b["from"] else ""
            said += f" to {b['to']}" if b["to"] else ""
            lines.append(f"  {names.get(b['session'], b['session'][:8])}: {said}")
        return lines
    if rule == "O1":
        how = ", ".join(f"{names.get(b['session'], b['session'][:8])} {b['kind'] or 'changed'} it" for b in c["by"])
        return [f"{c['file']}: {how}."]
    if rule == "O7":
        what = _function(c["symbol"]) if c["symbol"] else c["file"]
        lines = [f"{what}, named by both:"]
        for b in c["by"]:
            said = b["kind"] or "declared"
            said += f" {b['named']}, which holds it" if b["named"] else " it"
            lines.append(f"  {names.get(b['session'], b['session'][:8])}: {said}")
        return lines
    if rule == "W1":
        return [f"no change of code: both work in the folder {c['worktree']}."]
    if rule == "S1":
        what = _function(c["symbol"])
        kind = c["kind"] or "changed"
        contract = f", its contract {c['contract']}" if c["contract"] else ""
        lines = [f"{what}: {kind}{contract}" + (f" ({_reasons_text(c['reasons'])})." if c["reasons"] else ".")]
        commits = c.get("commits") or []
        if commits:
            lines.append(f"In {len(commits)} commit{'s' if len(commits) != 1 else ''} of the branch it builds on that its "
                         f"copy lacks: {', '.join(x[:12] for x in commits)}.")
        if c["moved_to"]:
            lines.append(f"It moved to {_function(c['moved_to'])}.")
        return lines
    if rule == "S2":
        return [f"no change of code: {e['what']}."]
    return [e["what"]]


def _session_lines(s):
    if s["kind"] == "team":
        agents = [AGENTS.get(a, a) for a in s.get("agents") or []]
        what = "a teammate's branch" + (f" (their agent{'s' if len(agents) > 1 else ''}: {', '.join(agents)})"
                                        if agents else "")
    elif s["kind"] == "cloud":
        what = "a cloud agent's branch"
    elif s["agent"]:
        what = f"a {AGENTS.get(s['agent'], s['agent'])} session here"
    else:
        what = "a session the record no longer has"
    role = ROLES.get(s["role"], s["role"])
    lines = [f"  {role + ': ' if role else ''}{s['name']}, {what}, {'live' if s['live'] else 'ended'}"]
    for d in s["declared"]:
        items = ", ".join(list(d["paths"]) + list(d["symbols"])) or "nothing named"
        task = f'; task: "{d["task"]}"' if d.get("task") else ""
        lines.append(f"    declared {items} until {_local(d['until'])}{task}")
    for c in s["claimed"]:
        what = _function(c["target"]) if c["kind"] == "symbol" else (c["target"] + "/" if c["kind"] == "area"
                                                                       else c["target"])
        how = ", hard" if c["hard"] else ""
        end = f", ended {_local(c['ended'])}" if c["ended"] else f" until {_local(c['until'])}"
        lines.append(f"    claimed {what}{how}{end}" + (" (shared by their record: it only informs here)"
                                                         if c["informs"] else ""))
    if s["ticket"]:
        lines.append(f"    ticket {s['ticket']}")
    if s.get("task"):
        lines.append(f'    task: "{s["task"]}"')
    return lines


def _site(w, names):
    at = f"{w['file']}:{w['line']}" if w["line"] is not None else w["file"]
    whose = f", in the copy of {names.get(w['session'], w['session'][:8])}" if w["session"] else ""
    if w["what"] == "use":
        return f"{at}  in {w['in']}{whose}"
    if w["what"] == "import":
        return f"{at}  imports it{whose}"
    if w["what"] == "caller":
        return f"{at}  in {w['in']}, as the base commit has it" if w["in"] else f"{at}  as the base commit has it"
    if w["what"] == "definition":
        has = f", as {names.get(w['session'], w['session'][:8])} has it" if w["session"] else ""
        return f"{at}  {w['in']}{has}"
    if w["what"] == "route":
        return f"{at}  the route, handled by {w['in'] or '?'}{whose}"
    if w["what"] == "item":
        return (f"{w['in']} in {w['file']}" if w["in"] else w["file"]) + (
            f", named by {names.get(w['session'], w['session'][:8])}" if w["session"] else "")
    return at


def _event(h, names, e):
    who = names.get(h.get("session", ""), (h.get("session") or "?")[:8])
    kind = h["event"]
    if kind == "finding_opened":
        return "seen again" if h.get("again") else "first seen"
    if kind == "finding_resolved":
        return "resolved: it stopped holding"
    when = NOTE_KINDS.get(h.get("note_kind", ""), "")
    if h.get("note_kind") == "edit" and e["rule"] in ("O3", "O4"):
        when = f"before its next edit of {e['file']}"
    if kind == "note_written":
        return f"note written for {who}, {when}" if when else f"note written for {who}"
    if kind == "note_delivered":
        return f"delivered: {who} took the note"
    if kind == "note_withdrawn":
        return f"note for {who} withdrawn before it was taken"
    if kind == "together_checked":
        pair = " and ".join(s["name"] for s in e["sessions"])
        if h["result"] == "conflict":
            more = len(h["conflicts"]) - MAX_SITES
            said = "their changes conflict in " + (", ".join(h["conflicts"][:MAX_SITES]) or "some files") + (
                f" and {more} more" if more > 0 else "")
        else:
            said = TOGETHER.get(h["result"], "it could not be checked")
        return f"together check of {pair}: {said}"
    if kind == "labelled":
        return f"labelled {h['verdict']}" + (f': "{h["why"]}"' if h.get("why") else "")
    return kind


def _short(e):
    """A short paragraph about one finding, for orch why with no argument."""
    names = {s["id"]: s["name"] for s in e["sessions"]}
    n = e["number"]
    c, rule = e["change"], e["rule"]
    sites = list(e["where"])
    at = ", ".join(_place(w) for w in sites[:MAX_SITES]) + (f" and {len(sites) - MAX_SITES} more"
                                                            if len(sites) > MAX_SITES else "")
    two = [s["name"] for s in e["sessions"]]
    if rule in ("O3", "O4"):
        changer, receiver = names.get(e["sessions"][0]["id"]), names.get(e["sessions"][1]["id"])
        done = ("moved it" if c["kind"] == "moved" else "removed it") if rule == "O4" else "changed it" + (
            f" ({_reasons_text(c['reasons'])})" if c["reasons"] else "")
        said = f"{changer} {done}, and {receiver} uses it at {at}"
    elif rule == "O6":
        said = f"{two[0]} changed it" + (f" ({_reasons_text(c['reasons'])})" if c["reasons"] else "") + (
            f"; callers no session has updated: {at}")
    elif rule == "O5":
        said = f"{' and '.join(two)} both changed the route {c['route']}"
    elif rule == "O7":
        said = " and ".join(f"{names.get(b['session'], b['session'][:8])} {b['kind'] or 'declared'}"
                            for b in c["by"]) + " it"
    elif rule == "W1":
        said = f"{' and '.join(two)} both work in {c['worktree']}"
    else:
        said = f"{' and '.join(two)} both changed it"
    last = {}                                  # each note by its id: what last became of it
    for h in e["history"]:
        if h["event"] in ("note_written", "note_delivered", "note_withdrawn"):
            last[h["note"]] = (h["event"], h["session"])
    taken = [names.get(sid, sid[:8]) for event, sid in last.values() if event == "note_delivered"]
    withdrawn = sum(1 for event, _ in last.values() if event == "note_withdrawn")
    notes = "no note yet" if not last else f"{len(last)} note{'s' if len(last) != 1 else ''} written" + (
        f", taken by {', '.join(dict.fromkeys(taken))}" if taken else "") + (
        f", {withdrawn} withdrawn" if withdrawn else "") + ("" if taken or withdrawn else ", none taken yet")
    ref = str(n) if n is not None else '"' + e["key"] + '"'
    head = (f"#{n} " if n is not None else "") + f"{rule} {e['strength']}" + (", latent" if e["latent"] else "") + (
        f": {e['what']}.")
    return " ".join([head, _sentence(f"{e['rule_name']}: {said}"), f"First seen {_local(e['first_seen'])}; {notes}.",
                     e["settle"], f"Label it: orch label {ref} real|harmless|false."])


def _place(w):
    return f"{w['file']}:{w['line']}" if w["line"] is not None else w["file"]
