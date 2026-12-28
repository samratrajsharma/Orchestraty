"""``orch trail``: what each agent did, session by session, from the record alone.

``orch trail`` lists the sessions of the repository it runs in that were active in the last 24
hours: ``--since`` starts that time elsewhere, ``--repo`` names another repository and ``--all``
takes every repository the record has. A session is in it when it worked then (an agent's from
its start to its last event, a plain-git one while it was followed, a cloud agent's or a
teammate's branch from when it was first seen to its latest commit), or when something about it
happened then, such as its branch being merged. Each is told whole, as the record has it:

* its agent and kind (an agent's session, plain git, a cloud agent's or a teammate's branch), its
  branch and worktree, and its task line if it has one;
* when it started and ended (a branch: when it was first seen, and its latest commit);
* the files it changed and the contract changes among its functions, as the live map last saw them;
* its commits, each with how the record tied it to the session (``know.commits``);
* the notes it got (handed to its agent), and whether it acted on each by the proxy ``orch stats``
  uses;
* the findings it was in, found and resolved (latent ones left out, as ``orch findings`` does);
* its claims, its declarations and the handoffs made of it;
* when its branch was ready and when it was merged, and how (``know.merges``).

``orch trail --session <id>`` (the id, or its first characters) tells one session's story in time
order, from ``--since`` if given: when it started, its edits by file (paths only; the edits between
two other things are one line), its commits, the notes it got, the findings found and resolved, its
declarations, claims and handoffs, when it ended, and when its branch was ready and merged.

It reads the record without writing to it, and the handoffs in the state folder. It runs no git
command (but to find the repository a folder is in), makes no network call, runs no model and uses
no randomness: the same record gives the same trail. It shows paths, functions, rule ids,
sessions, agents, branches, commit ids and times; never a prompt, file contents, a diff, a commit
message, a note's text, a command or its output. A task line is people's words: it comes only with
``with_lines``, which the command asks for on a terminal and for ``--with-lines``.
"""
import bisect
import calendar
import json
import os
import re
import time
from datetime import datetime

from orchestraty import adapters, claims, config, feedback, mergeorder, sessionkinds, stats
from orchestraty.coordinator.record import Record
from orchestraty.delivery.notes import printable
from orchestraty.feedback import Refused
from orchestraty.know import commits, digest, merges

TRAIL_SCHEMA = 1
NS = 1_000_000_000
DAY = 86400
MAX_ITEMS = 10                  # lines under a heading, and names in a line; --json has them all
MAX_NAME = 120
MAX_HANDOFF_BYTES = 4 * 1024 * 1024
CHUNK = 500                     # values in one SQL IN (...)
ZONE = None                     # a fixed time zone to tell times in instead of the computer's (tests)
KINDS = {sessionkinds.LEVEL0: "plain_git", sessionkinds.CLOUD: "cloud", sessionkinds.TEAM: "team"}
TIED = {commits.REFLOG: "in its worktree", commits.EVENTS: "in a shared worktree, by its events",
        commits.SHARED: "in a shared worktree, given to each session there", commits.BRANCH: "on its branch"}
READY_WORDS = {"pushed": "pushed", "ended": "its session ended", "seen": "first seen",
               "merged": "merged before it was pushed"}
STATUS_WORDS = {"A": "added", "D": "deleted"}
CONTRACT_WORDS = {"breaking": "breaking", "review": "to review"}
# The story's order for things at the same time
STEPS = ("started", "declared", "claimed", "edits", "commit", "note", "finding_opened", "finding_resolved", "handoff",
         "ended", "claim_ended", "ready", "merged")
RANK = {kind: i for i, kind in enumerate(STEPS)}


def kind_of(agent):
    """What kind of session an agent's is: ``agent``, ``plain_git``, ``cloud`` or ``team``."""
    return KINDS.get(agent, "agent")


# ------------------------------------------------------------------------------- time
def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def _ns(ns):
    return _iso(ns / NS) if ns is not None else None


_ISO = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)Z")


def _seconds(iso):
    """Seconds since the epoch of a time as _iso writes it, read without time.strptime: a long trail
    reads tens of thousands, and strptime takes most of its time."""
    m = _ISO.fullmatch(iso)
    if m is None:
        raise ValueError(f"not a UTC time: {iso!r}")
    return calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0))


def _local(seconds):
    return datetime.fromtimestamp(seconds, ZONE) if ZONE is not None else datetime.fromtimestamp(seconds)


class _Clock:
    """Times in local words: HH:MM on the day `today` (by default the day the trail is made), else
    with their day too."""

    def __init__(self, as_of):
        self.today = _local(_seconds(as_of)).date()

    def day(self, iso):
        return _local(_seconds(iso)).date()

    def stamp(self, iso):
        """Wed 23 Dec 10:12 (with the year when it is not this one's)."""
        t = _local(_seconds(iso))
        year = f" {t.year}" if t.year != self.today.year else ""
        return f"{digest.WEEKDAYS[t.weekday()][:3]} {t.day} {digest.MONTHS[t.month - 1][:3]}{year} {t:%H:%M}"

    def at(self, iso):
        t = _local(_seconds(iso))
        return f"{t:%H:%M}" if t.date() == self.today else self.stamp(iso)


def _since(since, now):
    if since is not None and since > now:
        raise Refused("--since names a time after now")


# ------------------------------------------------------------------------------- the trail
def collect(state, here=None, since=None, everywhere=False, now=None, with_lines=False):
    """The trail of the sessions active from `since` (seconds; default: 24 hours before now) to
    now, in the repository (or folder project) holding the folder `here` (default: the working
    folder), or with `everywhere` in every repository the record has. `with_lines`: task lines too.
    Reads the record without writing to it."""
    now = time.time() if now is None else now
    _since(since, now)
    start = now - DAY if since is None else float(since)
    only = None if everywhere else digest.repository(state, here or os.getcwd())
    data = {"schema": TRAIL_SCHEMA, "as_of": _iso(now),
            "window": {"start": _iso(start), "end": _iso(now), "since": since is not None},
            "everywhere": bool(everywhere), "repositories": []}
    if not os.path.exists(state.record):                    # connecting would make one
        if only is not None:
            data["repositories"].append({"name": only[1], "common_dir": only[0], "sessions": []})
        return data
    record = Record(state.record, readonly=True)
    try:
        facts = _Facts(record, state, config.load(state), with_lines)
        if only is not None:
            rid = record.known_repo(only[0])
            row = facts.repos.get(rid)
            chosen = [(row["common_dir"] if row else only[0], only[1], rid)]
        else:
            chosen = [(r["common_dir"], r["name"], r["id"])
                      for r in sorted(facts.repos.values(), key=lambda r: (r["name"].lower(), r["common_dir"]))]
        active = facts.active(int(start * NS), int(now * NS), {rid for _, _, rid in chosen if rid is not None})
        for common_dir, name, rid in chosen:
            sids = sorted((sid for sid in active if facts.rows[sid]["repo_id"] == rid), key=facts.order)
            if sids or only is not None:
                data["repositories"].append({"name": name, "common_dir": common_dir,
                                             "sessions": [facts.session(sid) for sid in sids]})
    finally:
        record.close()
    return data


def story(state, ref, since=None, now=None, with_lines=False):
    """One session's facts and its story in time order, from `since` (seconds) if given. `ref`:
    its id, or the first characters of it. Reads the record without writing to it."""
    now = time.time() if now is None else now
    _since(since, now)
    sid = feedback.session_ref(state, ref)
    record = Record(state.record, readonly=True)
    try:
        facts = _Facts(record, state, config.load(state), with_lines)
        steps = []
        s = facts.session(sid, steps)
        lo = int(since * NS) if since is not None else None
        told = _told(steps, facts.edits(sid, lo), lo)
        repo = facts.repos.get(facts.rows[sid]["repo_id"])
    finally:
        record.close()
    return {"schema": TRAIL_SCHEMA, "as_of": _iso(now), "since": _iso(since) if since is not None else None,
            "repository": {"name": repo["name"], "common_dir": repo["common_dir"]} if repo else None,
            "session": s, "story": told}


def _told(steps, edits, lo):
    """The story: its steps in time order, from `lo` (ns) if given, with the edits between two
    steps as one, by file. `steps`: [(ns, kind, order, item)]; `edits`: [(ns, path)] in order."""
    steps = sorted((x for x in steps if lo is None or x[0] >= lo), key=lambda x: (x[0], RANK[x[1]], x[2]))
    times = [x[0] for x in steps]
    groups = {}
    for ts, path in edits:
        g = groups.setdefault(bisect.bisect_right(times, ts), {"first": ts, "last": ts, "files": {}})
        g["last"] = ts
        g["files"][path] = g["files"].get(path, 0) + 1            # in the order of their first edit
    out = []
    for i in range(len(steps) + 1):
        g = groups.get(i)
        if g is not None:
            out.append({"kind": "edits", "time": _ns(g["first"]), "until": _ns(g["last"]),
                        "edits": sum(g["files"].values()),
                        "files": [{"path": p, "edits": n} for p, n in g["files"].items()]})
        if i < len(steps):
            out.append(dict(steps[i][3], kind=steps[i][1], time=_ns(steps[i][0])))
    return out


class _Facts:
    """What the record holds about the sessions of a trail, read as they are asked for."""

    def __init__(self, record, state, cfg, with_lines):
        self.record, self.state, self.lines = record, state, with_lines
        self.acted_ns = max(1, cfg["acted_minutes"]) * 60 * NS
        self.teams = {t["session_id"]: t for t in record.team_sessions()}
        self.rows = {s["id"]: s for s in record.sessions()}
        self.named = {sid: dict(s, people=self.teams[sid]["people"], own=bool(self.teams[sid]["own"]))
                      if sid in self.teams else s for sid, s in self.rows.items()}
        self.repos = {r["id"]: r for r in record.repos()}
        self.branches = {}                                  # session id -> [(branch, {kind: (ts, detail)})]
        for (sid, branch), got in merges.recorded(record).items():
            self.branches.setdefault(sid, []).append((branch, got))
        self._tables, self._findings, self._finding, self._grouped, self._names = {}, {}, {}, {}, {}

    def has(self, table):
        if table not in self._tables:
            self._tables[table] = self.record.has_table(table)
        return self._tables[table]

    def name(self, sid):
        """A session as orch merge-order names it: its branch, a teammate's by person and branch
        (each session's worked out once)."""
        if sid not in self._names:
            self._names[sid] = mergeorder.name(self.named.get(sid), sid)
        return self._names[sid]

    # which sessions
    def span(self, s):
        """(from, to) in ns: when a session worked, as far as the record tells."""
        kind = kind_of(s["agent"])
        if kind == "cloud":                                 # first seen, and its latest commit
            return min(s["started"], s["last_seen"]), max(s["started"], s["last_seen"])
        if kind == "team":
            tip = (self.teams.get(s["id"]) or {}).get("tip_time") or 0
            times = [s["started"], s["last_seen"]] + ([tip * NS] if tip else [])
            return min(times), max(times)
        return s["started"], s["last_seen"]

    def order(self, sid):
        return (self.span(self.rows[sid])[0], self.name(sid), sid)

    def active(self, lo, hi, rids):
        """The sessions of the repositories `rids` that worked between `lo` and `hi` (ns), or that
        something happened about then: a change the log has (its branch ready or merged), a commit."""
        found = set()
        for sid, s in self.rows.items():
            first, last = self.span(s)
            if s["repo_id"] in rids and first <= hi and last >= lo:
                found.add(sid)
        queries = []
        if self.has("changes"):
            queries.append("SELECT DISTINCT session_id FROM changes WHERE ts >= ? AND ts <= ? AND session_id != ''")
        if self.has("session_commits"):
            queries.append("SELECT DISTINCT session_id FROM session_commits WHERE commit_time >= ? AND "
                           "commit_time <= ?")
        for sql in queries:
            for (sid,) in self.record.db.execute(sql, (lo, hi)):
                if sid in self.rows and self.rows[sid]["repo_id"] in rids:
                    found.add(sid)
        return found

    # rows several sessions share, grouped by session once
    def _group(self, what):
        if what not in self._grouped:
            out = {}
            if what == "claims":
                rows = self.record.claims()
            elif what == "declarations":
                rows = self.record.declarations()
            elif what == "planned":
                rows = self.record.team_planned() if self.has("team_planned") else []
            elif what == "notes":
                rows = [dict(r) for r in self.record.db.execute(
                    "SELECT id, finding_key, session_id, kind, delivered FROM notes WHERE state = 'delivered' AND "
                    "delivered IS NOT NULL ORDER BY delivered, id")]
            elif what == "lives":                           # each time a session started and ended
                rows = [dict(r) for r in self.record.db.execute(
                    "SELECT id, ts, kind, session_id FROM changes WHERE kind IN ('session_started', 'session_ended') "
                    "ORDER BY id")] if self.has("changes") else []
            else:
                rows = _handoffs(self.state)
            for r in rows:
                out.setdefault(r["session_id"], []).append(r)
            self._grouped[what] = out
        return self._grouped[what]

    def finding(self, key):
        if key not in self._finding:
            self._finding[key] = self.record.finding(key)
        return self._finding[key]

    def repo_findings(self, rid):
        if rid not in self._findings:
            self._findings[rid] = self.record.findings(repo_id=rid, states=None)
            for x in self._findings[rid]:
                self._finding[x["key"]] = x
        return self._findings[rid]

    # one session
    def session(self, sid, steps=None):
        """The facts of one session, for --json (the text is made from them). With `steps`, a list,
        each thing that happened in it is added there for its story: (ns, kind, order, item)."""
        s, team = self.rows[sid], self.teams.get(sid)
        kind, live = kind_of(s["agent"]), s["state"] == "live"
        lives = self._group("lives").get(sid, [])
        ends = [r["ts"] for r in lives if r["kind"] == "session_ended"]
        ended = None if live else (ends[-1] if ends else s["last_seen"])
        files, unattributed, symbols = self.record.changes(sid)
        out = {"session": sid, "name": self.name(sid), "agent": s["agent"], "kind": kind, "branch": s["branch"],
               "worktree": s["worktree"], "live": live, "started": _ns(s["started"]),
               "last_event": _ns(s["last_seen"]) if kind in ("agent", "plain_git") else None,
               "latest_commit": None, "ended": _ns(ended), "ended_why": "" if live else s["note"],
               "agents": [str(a) for a in (team or {}).get("agents") or []], "ticket": ""}
        if kind == "cloud":
            out["latest_commit"] = _ns(s["last_seen"])
        elif kind == "team" and team and team.get("tip_time"):
            out["latest_commit"] = _iso(team["tip_time"])
        out["ticket"], line = self.task(s, team)
        if self.lines:
            out["task"] = line
        out.update(files=[{"path": p, "status": st} for p, st in sorted(files.items())],
                   unattributed=sorted(unattributed),
                   contracts=[{"symbol": c["symbol"], "kind": c["kind"], "change": c["change"],
                               "contract": c["contract"]} for c in symbols if _contract(c)],
                   commits=self.commits(sid, steps), notes=self.notes(s, steps), findings=self.findings(s, steps),
                   claims=self.claims(s, kind, steps), declarations=self.declarations(sid, steps),
                   handoffs=self.handoffs(sid, steps), branches=self.ready_and_merged(sid, steps))
        if steps is not None:
            if lives:
                last_end = None if live else max((r["id"] for r in lives if r["kind"] == "session_ended"), default=None)
                for i, r in enumerate(lives):
                    if r["kind"] == "session_started":
                        steps.append((r["ts"], "started", r["id"], {"again": i > 0}))
                    else:                                   # why it ended is known for its last end only
                        steps.append((r["ts"], "ended", r["id"], {"why": s["note"] if r["id"] == last_end else ""}))
            else:                                           # a record before the change log
                steps.append((s["started"], "started", 0, {"again": False}))
                if ended is not None:
                    steps.append((ended, "ended", 0, {"why": s["note"]}))
        return out

    def task(self, s, team):
        """(ticket, task line) of a session: a teammate's from their record, else what its user
        confirmed with orch team task, else the latest line it declared with its work."""
        if team is not None:
            task = team["task"] if isinstance(team["task"], dict) else {}
            return str(task.get("ticket") or ""), str(task.get("line") or "")
        confirmed = self.record.confirmed(s["id"])
        if confirmed and (confirmed["ticket"] or confirmed["line"]):
            return confirmed["ticket"], confirmed["line"]
        said = [d["task"] for d in self._group("declarations").get(s["id"], []) if d.get("task")]
        return "", said[-1] if said else ""

    def commits(self, sid, steps=None):
        out = []
        for i, c in enumerate(commits.commits_of(self.record, sid)):
            out.append({"commit": c.commit, "time": _ns(c.commit_time), "how": c.how})
            if steps is not None:
                steps.append((c.commit_time, "commit", i, {"commit": c.commit, "how": c.how}))
        return out

    def notes(self, s, steps=None):
        """The notes handed to the session's agent, oldest first, and whether it acted on each."""
        out = []
        for n in self._group("notes").get(s["id"], []):
            x = self.finding(n["finding_key"])
            item = {"note": n["id"], "kind": n["kind"], "delivered": _ns(n["delivered"]),
                    "acted_on": self.acted(n, x, s), "finding": self.ref(x, s["id"]) if x else None,
                    "claim": None if x else self.claim_ref(n["finding_key"])}
            out.append(item)
            if steps is not None:
                steps.append((n["delivered"], "note", n["id"], {
                    "note": n["id"], "note_kind": n["kind"], "acted_on": item["acted_on"], "finding": item["finding"],
                    "claim": item["claim"]}))
        return out

    def acted(self, n, x, s):
        """The proxy orch stats uses: within acted_minutes of its delivery the session edited a
        file the note cites, or the finding stopped holding while it was live."""
        if x is None:
            return False
        rows = [dict(r) for r in self.record.db.execute(
            "SELECT ts, session_id, cwd, file_path FROM events WHERE session_id = ? AND ts >= ? AND ts <= ? "
            "AND event = 'PostToolUse' AND file_path IS NOT NULL ORDER BY id",
            (n["session_id"], n["delivered"], n["delivered"] + self.acted_ns))]
        return stats.acted_on(n, x, s, stats._edits(rows, self.rows), self.acted_ns)

    def ref(self, x, sid):
        """A finding in brief: its rule, strength, what it is about, and the other sessions in it."""
        return {"key": x["key"], "rule": x["rule"], "strength": x["strength"], "what": feedback.what(x),
                "with": [{"session": o, "name": self.name(o)} for o in x["sessions"] if o != sid]}

    def claim_ref(self, key):
        """The claim a note is about: what it claims and whose it is (all null when unknown)."""
        claim_id = claims.from_note_key(key)
        c = self.record.claim(claim_id) if claim_id is not None else None
        if c is None:
            return {"key": key, "target": None, "session": None, "name": None}
        return {"key": key, "target": c["target"], "session": c["session_id"], "name": self.name(c["session_id"])}

    def findings(self, s, steps=None):
        sid = s["id"]
        mine = [x for x in self.repo_findings(s["repo_id"]) if (sid in x["sessions"] or sid in (x["changer"],
                                                                                             x["receiver"]))
                and not x["detail"].get("latent")]
        mine.sort(key=lambda x: (x["first_seen"], x["key"]))
        out = [dict(self.ref(x, sid), role="changer" if x["changer"] == sid else "receiver"
                    if x["receiver"] == sid else "", first_seen=_ns(x["first_seen"]), resolved=_ns(x["resolved"]),
                    open=x["state"] == "open") for x in mine]
        if steps is not None:
            refs = {f["key"]: {k: f[k] for k in ("key", "rule", "strength", "what", "with", "role")} for f in out}
            for ts, kind, order, key in self._found(mine):
                steps.append((ts, kind, order, {"finding": refs[key]}))
        return out

    def _found(self, mine):
        """[(ns, finding_opened or finding_resolved, order, key)] of these findings, from the change log
        (a finding resolved and found again has each), else from when each was first seen and resolved."""
        if not self.has("changes"):
            return ([(x["first_seen"], "finding_opened", 0, x["key"]) for x in mine]
                    + [(x["resolved"], "finding_resolved", 0, x["key"]) for x in mine if x["resolved"]])
        keys, out = [x["key"] for x in mine], []
        for i in range(0, len(keys), CHUNK):
            part = keys[i:i + CHUNK]
            out += [(r["ts"], r["kind"], r["id"], r["finding_key"]) for r in self.record.db.execute(
                "SELECT id, ts, kind, finding_key FROM changes WHERE kind IN ('finding_opened', 'finding_resolved') "
                "AND finding_key IN (%s)" % ", ".join("?" * len(part)), part)]
        return out

    def claims(self, s, kind, steps=None):
        """Its claims (orch claim, the MCP tool claim); a teammate's, those their record shares,
        which only inform here."""
        if kind == "team":
            out = [{"claim": None, "kind": r["kind"], "target": r["target"], "file": r["file"],
                    "hard": bool(r["hard"]), "since": _ns(r["since"]), "until": _ns(r["until"]), "ended": None,
                    "why": "", "informs": True} for r in self._group("planned").get(s["id"], [])]
            raw = [(r["since"], None) for r in self._group("planned").get(s["id"], [])]
        else:
            rows = self._group("claims").get(s["id"], [])
            out = [{"claim": c["id"], "kind": c["kind"], "target": c["target"], "file": c["file"],
                    "hard": bool(c["hard"]), "since": _ns(c["ts"]), "until": _ns(c["expires"]),
                    "ended": _ns(c["ended"]), "why": c["why"] if c["ended"] is not None else "", "informs": False}
                   for c in rows]
            raw = [(c["ts"], c["ended"]) for c in rows]
        if steps is not None:
            for i, (c, (since, ended)) in enumerate(zip(out, raw)):
                about = dict({k: c[k] for k in ("claim", "target", "file", "hard", "until", "informs")},
                             claim_kind=c["kind"])
                steps.append((since, "claimed", i, dict(about)))
                if ended is not None:
                    steps.append((ended, "claim_ended", i, dict(about, why=c["why"])))
        return out

    def declarations(self, sid, steps=None):
        out = []
        for d in self._group("declarations").get(sid, []):
            item = {"paths": list(d["paths"]), "symbols": list(d["symbols"]), "since": _ns(d["ts"]),
                    "until": _ns(d["expires"])}
            if self.lines:
                item["task"] = d["task"]
            out.append(item)
            if steps is not None:
                steps.append((d["ts"], "declared", d["id"], {k: v for k, v in item.items() if k != "since"}))
        return out

    def handoffs(self, sid, steps=None):
        out = []
        for h in self._group("handoffs").get(sid, []):
            out.append({"handoff": h["id"], "made": h["made"]})
            if steps is not None:
                steps.append((_seconds(h["made"]) * NS, "handoff", h["id"], {"handoff": h["id"]}))
        return out

    def ready_and_merged(self, sid, steps=None):
        """When each branch of the session was ready and merged, and how, as know.merges recorded."""
        out = []
        for branch, got in self.branches.get(sid, []):
            ready, merged = got.get(merges.READY), got.get(merges.MERGED)
            item = {"branch": branch,
                    "ready": {"time": _ns(ready[0]), "how": _text(ready[1], "how"),
                              "commit": _text(ready[1], "commit")} if ready else None,
                    "merged": {"time": _ns(merged[0]), "how": _text(merged[1], "how"),
                               "commit": _text(merged[1], "commit"), "into": _text(merged[1], "into")}
                    if merged else None,
                    "seconds": (merged[0] - ready[0]) // NS if ready and merged else None}
            out.append(item)
            if steps is not None:
                for kind, got_one, part in (("ready", ready, item["ready"]), ("merged", merged, item["merged"])):
                    if got_one:
                        steps.append((got_one[0], kind, branch,
                                      dict({k: v for k, v in part.items() if k != "time"}, branch=branch)))
        out.sort(key=lambda b: ((b["ready"] or b["merged"])["time"], b["branch"]))
        return out

    def edits(self, sid, lo=None):
        """[(ns, path)] of the session's edits, in order, from `lo` (ns): each file an agent's tool
        edited, as a path in its worktree (as the record has it when outside)."""
        s = self.rows[sid]
        top = s["worktree"]
        out = []
        for r in self.record.db.execute("SELECT ts, cwd, file_path FROM events WHERE session_id = ? AND ts >= ? AND "
                                        "event = 'PostToolUse' AND file_path IS NOT NULL ORDER BY ts, id",
                                        (sid, lo if lo is not None else -(2 ** 63))):
            out.append((r["ts"], _in(top, r["cwd"], r["file_path"])))
        return out


def _in(top, cwd, path):
    """A file an event names, as a path in the worktree `top` (posix), or as the record has it."""
    full = os.path.normpath(path if os.path.isabs(path) else os.path.join(cwd or top or "", path))
    if not top:
        return full
    try:
        rel = os.path.relpath(full, top)
    except ValueError:                                      # another drive
        return full
    if rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
        return full
    return rel.replace(os.sep, "/")


def _text(d, key):
    v = d.get(key)
    return v if isinstance(v, str) else ""


def _contract(change):
    """Whether a function's change is one of its contract: breaking, to review, or a removal."""
    return change.get("contract") in ("breaking", "review") or change["kind"] == "removed"


def _handoffs(state):
    """[{"id", "made", "session_id"}] of the handoffs in the state folder (orch handoff), oldest
    first: only the packet's id, the time it was made and its session are read from it."""
    folder = os.path.join(state.root, "handoffs")
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
    except OSError:
        return []
    out = []
    for name in names:
        path = os.path.join(folder, name)
        try:
            if os.path.getsize(path) > MAX_HANDOFF_BYTES:
                continue
            with open(path, encoding="utf-8") as fh:
                packet = json.load(fh)
            sid, made, packet_id = packet["session"]["id"], packet["made"], packet["id"]
            _seconds(made)
        except (OSError, ValueError, KeyError, TypeError):
            continue                                        # not a packet, or one being written
        if isinstance(sid, str) and isinstance(packet_id, str):
            out.append({"id": packet_id, "made": made, "session_id": sid})
    out.sort(key=lambda h: (h["made"], h["id"]))
    return out


# ------------------------------------------------------------------------------- the words
def _p(text, limit=MAX_NAME):
    return printable(text or "?", limit)


def _names(items, limit=MAX_ITEMS):
    """a.py, b.py and c.py; past `limit`, how many more."""
    items = list(items)
    if len(items) > limit:
        return ", ".join(items[:limit]) + f" and {len(items) - limit} more"
    if not items:
        return ""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _who(s):
    """The agent of a session, in words."""
    if s["kind"] == "plain_git":
        return "plain git"
    if s["kind"] == "cloud":
        return "a cloud agent"
    if s["kind"] == "team":
        return "team sync" + (f": {', '.join(adapters.title(a) for a in s['agents'])}" if s["agents"] else "")
    return adapters.title(s["agent"])


def _head(s):
    """A session's first line: its name, its agent, its id and where it worked."""
    where = f", in {_p(os.path.basename(s['worktree']) or s['worktree'])}" if s["worktree"] else ""
    return f"{_p(s['name'])} ({_p(_who(s))}, session {_p(s['session'][:8])}){where}"


def _when(s, clock):
    """When a session worked, in a line."""
    if s["kind"] in ("cloud", "team"):
        parts = [f"first seen {clock.at(s['started'])}"]
        if s["latest_commit"]:
            parts.append(f"latest commit {clock.at(s['latest_commit'])}")
        parts.append("still followed" if s["live"] else _ended(s, clock, at=True))
        return ", ".join(parts)
    end = s["last_event"] if s["live"] else s["ended"]
    took = digest.duration(_seconds(end) - _seconds(s["started"]))
    return f"{clock.at(s['started'])} to {clock.at(end)} ({took}), " + ("still live" if s["live"] else _ended(s, clock))


def _ended(s, clock, at=False):
    words = f"ended {clock.at(s['ended'])}" if at else "ended"
    return words + _why(s["ended_why"])


def _why(note):
    """Why a session ended, as words after "ended" (a hooked session's note starts with that word)."""
    if note.startswith("ended: "):
        note = note[len("ended: "):]
    return f": {_p(note)}" if note and note != "ended" else ""


def _finding_words(f):
    """strong O3 a.py::charge -> b.py with fix/tax"""
    others = [_p(o["name"]) for o in f["with"]]
    return f"{f['strength']} {f['rule']} {_p(f['what'])}" + (f" with {_names(others)}" if others else "")


def _about(n):
    """What a note is about, in words."""
    if n["finding"] is not None:
        return _finding_words(n["finding"])
    c = n["claim"]
    if c["target"] is not None:
        return f"a claim on {_p(c['target'])} by {_p(c['name'])}"
    if str(c["key"]).startswith("tclaim|"):
        return "a teammate's claim"
    return "a claim" if claims.from_note_key(c["key"]) is not None else "a finding the record no longer has"


def _claimed(c, kind="kind"):
    """What a claim reserves, in a few words; `kind`: the field its kind is in."""
    return _p(claims.describe({"kind": c[kind], "target": c["target"], "file": c["file"]}))


def _claim_words(c, clock):
    words = (_claimed(c) + (", hard" if c["hard"] else "")
             + f", from {clock.at(c['since'])} until {clock.at(c['until'])}")
    if c["informs"]:
        return words + " (shared by their record: it only informs here)"
    if c["ended"] is not None and c["ended"] < c["until"]:
        words += f", ended {clock.at(c['ended'])}" + (f" ({_p(c['why'])})" if c["why"] else "")
    return words


def _declared(d):
    names = f" ({', '.join(_p(x.split('::')[-1]) for x in d['symbols'])})" if d["symbols"] else ""
    return f"{_names([_p(x) for x in d['paths']]) or 'nothing named'}{names}"


def _task_words(d):
    return f'; task: "{_p(d["task"], 500)}"' if d.get("task") else ""


def _merged_words(m, clock):
    return (f"merged at {clock.at(m['time'])}" + (f" into {_p(m['into'])}" if m["into"] else "")
            + (f" ({_p(m['how'])})" if m["how"] else ""))


def _branch_words(b, s, clock):
    """its branch: ready at 12:31 (pushed), merged at 14:02 into origin/main (merge), 1 hour later"""
    parts = []
    if b["ready"]:
        parts.append(f"ready at {clock.at(b['ready']['time'])} ({READY_WORDS.get(b['ready']['how'], 'ready')})")
    if b["merged"]:
        parts.append(_merged_words(b["merged"], clock))
        if b["seconds"]:
            parts[-1] += f", {digest.duration(b['seconds'])} after it was ready"
    else:
        parts.append("not merged")
    return ("its branch" if b["branch"] == s["branch"] else _p(b["branch"])) + ": " + ", ".join(parts)


def _listing(title, n, items, indent):
    """A heading with a count, and a line for each item (at most MAX_ITEMS)."""
    lines = [f"{indent}{title}:"]
    shown = items[:MAX_ITEMS]
    lines += [f"{indent}  {item}" for item in shown]
    if n > len(shown):
        lines.append(f"{indent}  and {n - len(shown)} more")
    return lines


def _summary(s, clock, indent):
    """A session's lines that hold over its whole time: when, its task, what it changed."""
    lines = [indent + _when(s, clock)]
    if s["ticket"] or s.get("task"):
        lines.append(indent + "task: " + " ".join(([_p(s["ticket"], 80)] if s["ticket"] else [])
                                               + ([f'"{_p(s["task"], 500)}"'] if s.get("task") else [])))
    if s["files"]:
        lines.append(indent + f"changed {digest.count(len(s['files']), 'file')}: " + _names(
            [_p(f["path"]) + (f" ({STATUS_WORDS[f['status']]})" if f["status"] in STATUS_WORDS else "")
             for f in s["files"]]))
    if s["unattributed"]:
        lines.append(indent + f"{digest.count(len(s['unattributed']), 'more file')} changed in its worktree may be "
                              f"another session's: " + _names([_p(p) for p in s["unattributed"]]))
    if s["contracts"]:
        lines.append(indent + f"{digest.count(len(s['contracts']), 'contract change')}: " + _names(
            [_p(c["symbol"]) + f" ({'removed' if c['kind'] == 'removed' else CONTRACT_WORDS.get(c['contract'], '?')})"
             for c in s["contracts"]]))
    return lines


def session_lines(s, clock, indent="  "):
    """The lines that tell one session whole, under its first line."""
    lines = _summary(s, clock, indent)
    if s["commits"]:
        lines += _listing(digest.count(len(s["commits"]), "commit"), len(s["commits"]),
                          [f"{c['commit'][:12]} at {clock.at(c['time'])}, {TIED.get(c['how'], _p(c['how']))}"
                           for c in s["commits"]], indent)
    if s["notes"]:
        acted = sum(1 for n in s["notes"] if n["acted_on"])
        title = digest.count(len(s["notes"]), "note") + (f", {acted} acted on" if acted else ", none acted on")
        said = [f"at {clock.at(n['delivered'])}, about {_about(n)}" + (", acted on" if n["acted_on"] else "")
                for n in s["notes"]]
        lines += _listing(title, len(s["notes"]), said, indent)
    if s["findings"]:
        lines += _listing(digest.count(len(s["findings"]), "finding"), len(s["findings"]),
                          [_finding_words(f) + f": found {clock.at(f['first_seen'])}"
                           + (", still open" if f["open"] else f", resolved {clock.at(f['resolved'])}"
                              if f["resolved"] else "") for f in s["findings"]], indent)
    if s["claims"]:
        lines += _listing(digest.count(len(s["claims"]), "claim"), len(s["claims"]),
                          [_claim_words(c, clock) for c in s["claims"]], indent)
    if s["declarations"]:
        lines += _listing(digest.count(len(s["declarations"]), "declaration"), len(s["declarations"]),
                          [f"{_declared(d)}, from {clock.at(d['since'])} until {clock.at(d['until'])}{_task_words(d)}"
                           for d in s["declarations"]], indent)
    if s["handoffs"]:
        lines.append(indent + f"{digest.count(len(s['handoffs']), 'handoff')}: " + _names(
            [f"{_p(h['handoff'])} at {clock.at(h['made'])}" for h in s["handoffs"]]))
    for b in s["branches"]:
        lines.append(indent + _branch_words(b, s, clock))
    return lines


def render(data):
    """The trail as orch trail prints it."""
    clock = _Clock(data["as_of"])
    w = data["window"]
    when = f"since {clock.stamp(w['start'])}" if w["since"] else "in the last 24 hours"
    repos = [r for r in data["repositories"] if r["sessions"]]
    if not repos:
        where = (f" in {_p(data['repositories'][0]['name'])}" if data["repositories"] and not data["everywhere"]
                 else " in any repository the record has")
        return f"No session was active{where} {when}.\n"
    title = (f"Trail since {clock.stamp(w['start'])}" if w["since"]
             else f"Trail of the last 24 hours, since {clock.stamp(w['start'])}")
    scope = "every repository the record has" if data["everywhere"] else _p(repos[0]["name"])
    lines = [f"{title}, for {scope}:"]
    indent = "  " if data["everywhere"] else ""
    for r in repos:
        if data["everywhere"]:
            lines += ["", _p(r["name"])]
        for s in r["sessions"]:
            lines += ["", indent + _head(s)] + session_lines(s, clock, indent + "  ")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------- the story, in words
def _step_words(x, s, clock):
    """One step of a session's story, in words (without its time)."""
    kind = x["kind"]
    if kind == "started":
        if s["kind"] in ("cloud", "team"):
            return "first seen again" if x["again"] else "first seen"
        return "started again" if x["again"] else "started"
    if kind == "ended":
        return "ended" + _why(x["why"])
    if kind == "edits":
        names = _names([_p(f["path"]) for f in x["files"]])
        if x["edits"] == 1:
            return f"edited {names}"
        until = f", until {_hm(x['until'])}" if x["until"] != x["time"] else ""
        files = f"{digest.count(len(x['files']), 'file')}: " if len(x["files"]) > MAX_ITEMS else ""
        return f"edited {files}{names} ({x['edits']} edits{until})"
    if kind == "commit":
        return f"commit {x['commit'][:12]}, {TIED.get(x['how'], _p(x['how']))}"
    if kind == "note":
        return f"note about {_about(x)}" + (", acted on" if x["acted_on"] else "")
    if kind == "finding_opened":
        return f"overlap found: {_finding_words(x['finding'])}"
    if kind == "finding_resolved":
        return f"overlap resolved: {_finding_words(x['finding'])}"
    if kind == "declared":
        return f"declared {_declared(x)} until {clock.at(x['until'])}{_task_words(x)}"
    if kind == "claimed":
        return (f"claimed {_claimed(x, 'claim_kind')}" + (" (hard)" if x["hard"] else "")
                + f" until {clock.at(x['until'])}"
                + (" (shared by their record: it only informs here)" if x["informs"] else ""))
    if kind == "claim_ended":
        return f"claim on {_claimed(x, 'claim_kind')} ended" + (f" ({_p(x['why'])})" if x["why"] else "")
    if kind == "handoff":
        return f"handoff {_p(x['handoff'])}"
    if kind == "ready":
        branch = "" if x["branch"] == s["branch"] else f"{_p(x['branch'])} "
        return f"{branch}ready ({READY_WORDS.get(x['how'], 'ready')})" + (
            f" at {x['commit'][:12]}" if x["commit"] else "")
    branch = "" if x["branch"] == s["branch"] else f"{_p(x['branch'])} "
    return (f"{branch}merged" + (f" into {_p(x['into'])}" if x["into"] else "") + (f" ({_p(x['how'])})" if x["how"]
                                                                                    else "")
            + (f" at {x['commit'][:12]}" if x["commit"] else ""))


def _hm(iso):
    return f"{_local(_seconds(iso)):%H:%M}"


def render_story(data):
    """One session's story as orch trail --session prints it."""
    clock = _Clock(data["as_of"])
    s = data["session"]
    where = f", {_p(data['repository']['name'])}" if data["repository"] else ""
    lines = [_head(s) + where + ":"] + _summary(s, clock, "  ")
    for b in s["branches"]:
        lines.append("  " + _branch_words(b, s, clock))
    if not data["story"]:
        since = f" since {clock.stamp(data['since'])}" if data["since"] else ""
        return "\n".join(lines + ["", f"Nothing in its story{since}."]) + "\n"
    day = None
    for x in data["story"]:
        if clock.day(x["time"]) != day:
            day = clock.day(x["time"])
            lines += ["", digest.day_words(day)]
        lines.append(f"  {_hm(x['time'])}  {_step_words(x, s, clock)}")
    return "\n".join(lines) + "\n"
