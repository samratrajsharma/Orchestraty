"""orch digest: one short summary instead of many pings, from the record alone.

For every watched repository, or the one --repo names, it says what happened between the sessions
in the last 24 hours (or on one local day, --day, or since a time, --since), and what is still
open. Its sections, in order (SECTIONS):

* the sessions that worked, each with its branch, its agent and for how long: an agent's session
  from its first to its last event in that time; a plain-git one (changes in a worktree with no
  agent) while it was followed in that time; a cloud agent's or a teammate's branch by its latest
  commit, when that commit is in that time;
* the commits made in that time, by session (know.commits: those the record tied to a session),
  each session with how many and when;
* the sessions' branches merged in that time (know.merges): into which ref of the default branch,
  how, and how long after the branch was ready;
* the overlaps found and resolved: the findings opened in that time (for the first time, or again
  after they were resolved) and those resolved, by strength (latent ones, which nothing uses yet,
  are left out, as orch findings leaves them out);
* the notes delivered (handed to their agent) in that time, and how many were acted on, by the
  proxy orch stats uses: within acted_minutes of its delivery, the receiving session edited a file
  the note cites, or the finding stopped holding while that session was live;
* the risks still open: the open medium and strong findings when the digest is made, each with
  the short number orch findings gives (orch label takes it, for 24 hours);
* the merge plan when the digest is made, one line per open branch in the order orch merge-plan
  gives, when two or more branches are open (know.mergeplan, reading the branches through git as
  orch merge-plan does, but without looking for the callers of what they change);
* the labels given in that time (each finding's latest), and the missed-note reports: when, and
  about which session. Never a label's reason or a report's words, which it does not even read.

The text comes from fixed templates. Each section is one function: it takes what the record holds
about one repository (a Facts) and returns a Section, with its facts for --json, a summary line,
and a line for each thing it counts. The repositories with nothing to say share one line, and a
digest with nothing in it at all is one line.

It reads the record without writing to it, and git only for the merge plan; the numbers it gives are
kept where orch findings keeps them (finding-numbers.json). With orch config digest on, the coordinator writes the digest of the
day before, in Markdown, to <state>/digests/YYYY-MM-DD.md at its first pass of each day, unless it
is there already, and keeps the last 30 (daily).

Days are the computer's local days; ZONE, a fixed time zone, takes its place when it is set (the
tests set it). Facts about the work, never about people: a session is named by its branch (a
teammate's branch as orch merge-order names it), and nothing is counted per person.
"""
import os
import re
import time
from collections import namedtuple
from datetime import date, datetime, timedelta

from orchestraty import adapters, claims, config, feedback, gitio, mergeorder, sessionkinds, stats
from orchestraty.coordinator.record import Record, repo_key, repo_name
from orchestraty.delivery.notes import printable
from orchestraty.feedback import Refused
from orchestraty.know import merges

DIGEST_SCHEMA = 1
KEEP = 30                       # daily files kept
FOLDER = "digests"
NS = 1_000_000_000
DAY = 86400
MAX_ITEMS = 10                  # lines under a summary; --json has them all
MAX_NAME = 120
STRENGTHS = ("strong", "medium", "weak")
RISKS = ("strong", "medium")
ZONE = None                     # a fixed time zone to count days in instead of the computer's (tests)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
_DAILY = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\.md$")
_MARKDOWN = re.compile(r"([\\`*_\[\]<>&|#])")

Window = namedtuple("Window", "start end day since")     # seconds; day: a local day or None; since: --since gave it
Section = namedtuple("Section", "name summary items data current")
"""One section of a digest: `summary`, a line of its own words (empty: nothing to say); `items`,
a line for each thing it counts (both as parts, see Name); `data`, its facts for --json;
`current`, True when it says what holds when the digest is made rather than what happened."""


class Name(str):
    """A name from the record (a branch, a path, a function) or a command, in a line: as it is in
    the text, as code in Markdown. The rest of a line is the digest's own words."""


# ------------------------------------------------------------------------------- time and words
def _local(seconds):
    return datetime.fromtimestamp(seconds, ZONE) if ZONE is not None else datetime.fromtimestamp(seconds)


def _midnight(day):
    """Seconds since the epoch at the start of the local `day`."""
    if ZONE is not None:
        return datetime(day.year, day.month, day.day, tzinfo=ZONE).timestamp()
    return time.mktime((day.year, day.month, day.day, 0, 0, 0, 0, 0, -1))


def today(now=None):
    """The local day `now` (seconds) is in."""
    return _local(time.time() if now is None else now).date()


def day_before(now=None):
    return today(now) - timedelta(days=1)


def parse_day(text):
    """--day: a date as YYYY-MM-DD."""
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text.strip()):
            return date.fromisoformat(text.strip())
    except ValueError:
        pass
    raise Refused(f"--day takes a date as YYYY-MM-DD, not {printable(text, 40)}")


def window(day=None, since=None, now=None):
    """What a digest covers, in seconds: the local `day`, the time from `since` to `now`, or the 24
    hours before `now`."""
    now = time.time() if now is None else now
    if day is not None:
        if day > today(now):
            raise Refused(f"--day names a day after today ({today(now).isoformat()})")
        return Window(_midnight(day), _midnight(day + timedelta(days=1)), day, False)
    if since is not None:
        if since > now:
            raise Refused("--since names a time after now")
        return Window(float(since), float(now), None, True)
    return Window(now - DAY, float(now), None, False)


def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def day_words(day):
    """Sunday 3 May 2026."""
    return f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]} {day.year}"


def _stamp(seconds):
    """Sun 3 May 10:12, local time."""
    t = _local(seconds)
    return f"{WEEKDAYS[t.weekday()][:3]} {t.day} {MONTHS[t.month - 1][:3]} {t:%H:%M}"


def _when(seconds, w):
    """A time in the digest's window: its hour in a one-day digest (24:00 at its very end), else its day too."""
    if w.day is None or not w.start <= seconds <= w.end:
        return _stamp(seconds)
    return "24:00" if seconds >= w.end else f"{_local(seconds):%H:%M}"


def count(n, one, many=None):
    """A number and its noun: count(1, "session") is "1 session", count(2, "session") "2 sessions"."""
    return f"{n} {one if n == 1 else (many or one + 's')}"


def duration(seconds):
    """3 hours 38 minutes, 1 hour, 45 minutes, under a minute."""
    minutes = int(max(0, seconds) // 60)
    if not minutes:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    return " ".join([count(hours, "hour")] * bool(hours) + [count(minutes, "minute")] * bool(minutes))


def _by(counts):
    return ", ".join(f"{n} {what}" for what, n in counts.items() if n)


def _listed(names, limit=5):
    """shop, tools and docs; past `limit` names, how many."""
    if len(names) > limit:
        return count(len(names), "other watched repository", "other watched repositories")
    names = [printable(n, MAX_NAME) for n in names]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _plain(parts):
    return "".join(printable(p or "?", MAX_NAME) if isinstance(p, Name) else p for p in parts)


def _md(parts):
    return "".join(_code(printable(p or "?", MAX_NAME)) if isinstance(p, Name) else p for p in parts)


def _code(text):
    """`text` as a Markdown code span, whatever backticks or spaces it holds."""
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text[:1] in ("`", " ") or text[-1:] in ("`", " ") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _md_text(text):
    """Text from the record in a Markdown heading, its markup characters escaped."""
    return _MARKDOWN.sub(r"\\\1", printable(text, MAX_NAME))


FOOTER = ("The numbers are those ", Name("orch findings"), " gives; they hold for 24 hours, and ",
          Name("orch label <number>"), " takes them.")


# ------------------------------------------------------------------------------- the facts
class Facts:
    """What the record holds about one repository for a digest: the sessions and what happened in
    the digest's time, and its risks open when the digest is made. The sections read it."""

    def __init__(self, name, common_dir, w, cfg, now):
        self.name, self.common_dir, self.window, self.as_of = name, common_dir, w, now
        self.acted_minutes = max(1, cfg["acted_minutes"])
        self.sessions = {}      # id -> every session the record has (a teammate's with its people)
        self.worked = []        # {"session", "kind", "start", "end"} in seconds; a branch's: no start
        self.committed = []     # {"session", "commits": [(commit, seconds, how)]}: each session's, in the window
        self.merged = []        # {"session", "branch", "at", "how", "into", "commit", "ready"} in the window
        self.overlaps = {}      # finding key -> {"finding", "opened": [seconds], "resolved": [seconds]} in the window
        self.delivered = []     # (note, its finding or None, acted on)
        self.risks = []         # open medium and strong findings, strong first, the latest first
        self.numbers = {}       # finding key -> short number
        self.labels = []        # (finding, verdict, seconds)
        self.missed = []        # (seconds, session id)
        self.plan = None        # the merge plan (know.mergeplan) when the digest is made; None: not read
        self._names = {}        # id -> its name, once its session is read

    def name_of(self, sid):
        """A session as orch merge-order names it: its branch, a teammate's by person and branch
        (each session's worked out once)."""
        name = self._names.get(sid)
        if name is None:
            name = mergeorder.name(self.sessions.get(sid), sid)
            if sid in self.sessions:
                self._names[sid] = name
        return name


def _read(state, cfg, w, now, only, numbered=True):
    """([Facts] of the repositories the digest covers, the missed-note reports in its time that
    name no session: None with `only`, one repository)."""
    lo, hi = int(w.start * NS), int(w.end * NS)
    unplaced = None if only else 0
    if not os.path.exists(state.record):                    # connecting would make one
        chosen = [only] if only else [(c, repo_name(c)) for c in config.watched(cfg)]
        return [Facts(name, c, w, cfg, now) for c, name in chosen], unplaced
    record = Record(state.record, readonly=True)
    try:
        repos = {r["key"]: r for r in record.repos()}
        chosen = [only] if only else [(c, repo_name(c)) for c in config.watched(cfg, [r["common_dir"]
                                                                                      for r in repos.values()])]
        facts, by_id = [], {}
        for common_dir, name in chosen:
            facts.append(Facts(name, common_dir, w, cfg, now))
            row = repos.get(repo_key(common_dir))
            if row is not None:
                by_id[row["id"]] = facts[-1]
        teams = {t["session_id"]: t for t in record.team_sessions()}
        sessions = {s["id"]: dict(s, people=teams[s["id"]]["people"], own=bool(teams[s["id"]]["own"]))
                    if s["id"] in teams else s for s in record.sessions()}
        for f in facts:
            f.sessions = sessions
        _worked(record, sessions, teams, by_id, lo, hi)
        _committed(record, sessions, by_id, lo, hi)
        _merged(record, sessions, by_id, lo, hi)
        findings = {x["key"]: x for x in record.findings(states=None)}
        for c in record.change_log(since=lo):
            x = findings.get(c["finding_key"]) if c["kind"] in ("finding_opened", "finding_resolved") else None
            f = by_id.get(x["repo_id"]) if x is not None and c["ts"] < hi and not x["detail"].get("latent") else None
            if f is not None:
                o = f.overlaps.setdefault(x["key"], {"finding": x, "opened": [], "resolved": []})
                o["opened" if c["kind"] == "finding_opened" else "resolved"].append(c["ts"] / NS)
        for x in findings.values():
            f = by_id.get(x["repo_id"])
            if f is not None and x["state"] == "open" and x["strength"] in RISKS and not x["detail"].get("latent"):
                f.risks.append(x)
        for f in facts:
            f.risks.sort(key=lambda x: (RISKS.index(x["strength"]), -x["last_seen"], x["key"]))
        _delivered(record, sessions, findings, by_id, lo, hi, max(1, cfg["acted_minutes"]) * 60 * NS)
        if record.has_table("labels"):
            latest = {}
            for r in record.db.execute("SELECT finding_key, verdict, ts FROM labels WHERE ts >= ? AND ts < ? "
                                       "ORDER BY ts, id", (lo, hi)):
                latest[r["finding_key"]] = (r["verdict"], r["ts"])       # in time order: the latest wins
            for key, (verdict, ts) in sorted(latest.items(), key=lambda item: (item[1][1], item[0])):
                f = by_id.get(findings[key]["repo_id"]) if key in findings else None
                if f is not None:
                    f.labels.append((findings[key], verdict, ts / NS))
        if record.has_table("missed"):                 # when and about which session: never the words
            for r in record.db.execute("SELECT ts, session_id FROM missed WHERE ts >= ? AND ts < ? ORDER BY ts, id",
                                       (lo, hi)):
                s = sessions.get(r["session_id"]) if r["session_id"] else None
                f = by_id.get(s["repo_id"]) if s is not None else None
                if f is not None:
                    f.missed.append((r["ts"] / NS, r["session_id"]))
                elif s is None and unplaced is not None:
                    unplaced += 1
    finally:
        record.close()
    keys = [x["key"] for f in facts for x in f.risks]
    try:
        numbers = feedback.number(state, keys, now) if keys and numbered else {}
    except OSError:                                   # a state folder that cannot keep them: no numbers
        numbers = {}
    for f in facts:
        f.numbers = numbers
    return facts, unplaced


def _worked(record, sessions, teams, by_id, lo, hi):
    """Each session that worked between `lo` and `hi` (ns), in the Facts of its repository."""
    for s in sessions.values():
        f = by_id.get(s["repo_id"])
        if f is None:
            continue
        if s["agent"] == sessionkinds.CLOUD:                     # its last_seen is its tip's commit time
            if lo <= s["last_seen"] < hi:
                f.worked.append({"session": s, "kind": "cloud", "start": None, "end": s["last_seen"] / NS})
        elif s["agent"] == sessionkinds.TEAM:
            tip = (teams.get(s["id"]) or {}).get("tip_time") or 0
            if lo <= tip * NS < hi:
                f.worked.append({"session": s, "kind": "team", "start": None, "end": float(tip)})
        elif s["started"] < hi and s["last_seen"] >= lo:
            if s["agent"] == sessionkinds.LEVEL0:
                f.worked.append({"session": s, "kind": "plain_git", "start": max(s["started"], lo) / NS,
                                 "end": min(s["last_seen"], hi) / NS})
                continue
            first, last = record.db.execute("SELECT MIN(ts), MAX(ts) FROM events WHERE session_id = ? AND ts >= ? "
                                            "AND ts < ?", (s["id"], lo, hi)).fetchone()
            if first is not None:
                f.worked.append({"session": s, "kind": "agent", "start": first / NS, "end": last / NS})


def _committed(record, sessions, by_id, lo, hi):
    """The commits each session made between `lo` and `hi` (ns), by their commit time, in the
    Facts of its repository (none on a record before schema 7)."""
    if not record.has_table("session_commits"):
        return
    made = {}
    for r in record.db.execute("SELECT session_id, commit_id, commit_time, how FROM session_commits WHERE "
                               "commit_time >= ? AND commit_time < ? ORDER BY commit_time, rowid", (lo, hi)):
        s = sessions.get(r["session_id"])
        f = by_id.get(s["repo_id"]) if s is not None else None
        if f is not None:
            made.setdefault(r["session_id"], (f, []))[1].append((r["commit_id"], r["commit_time"] / NS, r["how"]))
    for sid, (f, commits) in made.items():
        f.committed.append({"session": sessions[sid], "commits": commits})


def _merged(record, sessions, by_id, lo, hi):
    """The sessions' branches merged between `lo` and `hi` (ns), as know.merges recorded them, with
    when each was ready, in the Facts of its repository."""
    for (sid, branch), got in merges.recorded(record).items():
        m, ready = got.get(merges.MERGED), got.get(merges.READY)
        s = sessions.get(sid)
        f = by_id.get(s["repo_id"]) if s is not None and m is not None and lo <= m[0] < hi else None
        if f is not None:
            f.merged.append({"session": s, "branch": branch, "at": m[0] / NS, "how": _text(m[1], "how"),
                             "into": _text(m[1], "into"), "commit": _text(m[1], "commit"),
                             "ready": ready[0] / NS if ready else None})


def _text(d, key):
    v = d.get(key)
    return v if isinstance(v, str) else ""


def _delivered(record, sessions, findings, by_id, lo, hi, window_ns):
    """Each note handed to its agent between `lo` and `hi` (ns), and whether it was acted on (the
    proxy orch stats uses, from the edits of that session in the window after its delivery)."""
    for row in record.db.execute("SELECT id, finding_key, session_id, kind, delivered FROM notes WHERE state = "
                                 "'delivered' AND delivered >= ? AND delivered < ? ORDER BY delivered, id", (lo, hi)):
        n = dict(row)
        s = sessions.get(n["session_id"])
        f = by_id.get(s["repo_id"]) if s is not None else None
        if f is None:
            continue
        x = findings.get(n["finding_key"])
        claim_id = claims.from_note_key(n["finding_key"])
        n["claim"] = record.claim(claim_id) if x is None and claim_id is not None else None
        acted = False
        if x is not None:
            edits = [dict(r) for r in record.db.execute(
                "SELECT ts, session_id, cwd, file_path FROM events WHERE session_id = ? AND ts >= ? AND ts <= ? "
                "AND event = 'PostToolUse' AND file_path IS NOT NULL ORDER BY id",
                (n["session_id"], n["delivered"], n["delivered"] + window_ns))]
            acted = stats.acted_on(n, x, s, stats._edits(edits, sessions), window_ns)
        f.delivered.append((n, x, acted))


# ------------------------------------------------------------------------------- the sections
def _finding(x, facts):
    """A finding's facts for --json."""
    return {"key": x["key"], "rule": x["rule"], "strength": x["strength"], "symbol": x["symbol"], "file": x["file"],
            "what": feedback.what(x),
            "sessions": [{"session": sid, "name": facts.name_of(sid)} for sid in x["sessions"]]}


def _about(x, facts):
    """A finding in a line: its strength, its rule, what it is about and the sessions it is between."""
    parts = [f"{x['strength']} {x['rule']} ", Name(feedback.what(x))]
    names = [facts.name_of(sid) for sid in x["sessions"]]
    for i, name in enumerate(names):
        parts += [(" between " if len(names) > 1 else " in ") if i == 0 else " and " if i == len(names) - 1 else ", ",
                  Name(name)]
    return parts


def _who(s):
    if s is None:
        return "a session the record no longer has"
    if s["agent"] == sessionkinds.LEVEL0:
        return "plain git"
    if s["agent"] == sessionkinds.CLOUD:
        return "a cloud agent"
    if s["agent"] == sessionkinds.TEAM:
        return "team sync"
    return adapters.title(s["agent"])


def _cut(items):
    return items if len(items) <= MAX_ITEMS else items[:MAX_ITEMS] + [(f"and {len(items) - MAX_ITEMS} more",)]


def sessions_worked(facts):
    """The sessions that worked in the digest's time: their branch, their agent and for how long."""
    w = facts.window
    rows = sorted(facts.worked, key=lambda x: (x["end"] if x["start"] is None else x["start"],
                                               facts.name_of(x["session"]["id"]), x["session"]["id"]))
    items, data = [], []
    for x in rows:
        s = x["session"]
        name = Name(facts.name_of(s["id"]))
        if x["start"] is None:
            items.append((name, f" ({_who(s)}), latest commit at {_when(x['end'], w)}"))
        else:
            ended = s["state"] != "live" and s["last_seen"] < w.end * NS
            state = ", still live" if s["state"] == "live" else ", ended" if ended else ""
            items.append((name, f" ({_who(s)}), {_when(x['start'], w)} to {_when(x['end'], w)} "
                                f"({duration(x['end'] - x['start'])}){state}"))
        data.append({"session": s["id"], "kind": x["kind"], "agent": s["agent"], "name": str(name),
                     "branch": s["branch"], "start": _iso(x["start"]) if x["start"] is not None else None,
                     "end": _iso(x["end"]), "seconds": int(x["end"] - x["start"]) if x["start"] is not None else None,
                     "live": s["state"] == "live"})
    summary = (f"{count(len(rows), 'session')} worked",) if rows else ()
    return Section("sessions", summary, _cut(items), {"count": len(rows), "items": data}, False)


def commits_made(facts):
    """The commits made in the digest's time, by session: how many each made, and when."""
    w = facts.window
    rows = sorted(facts.committed, key=lambda x: (x["commits"][0][1], facts.name_of(x["session"]["id"]),
                                                  x["session"]["id"]))
    items, data = [], []
    for x in rows:
        s, made = x["session"], x["commits"]
        first, last = made[0][1], made[-1][1]
        when = f"at {_when(first, w)}" if len(made) == 1 else f"{_when(first, w)} to {_when(last, w)}"
        items.append((Name(facts.name_of(s["id"])), f" ({_who(s)}): {count(len(made), 'commit')}, {when}"))
        data.append({"session": s["id"], "name": facts.name_of(s["id"]), "agent": s["agent"], "branch": s["branch"],
                     "count": len(made), "commits": [{"commit": c, "time": _iso(t), "how": how} for c, t, how in made]})
    total = sum(len(x["commits"]) for x in rows)
    summary = (f"{count(total, 'commit')} by {count(len(rows), 'session')}",) if rows else ()
    return Section("commits", summary, _cut(items), {"count": total, "sessions": len(rows), "items": data}, False)


MERGE_WORDS = {"merge": ("merge", "merges"), "fast-forward": ("fast-forward", "fast-forwards"),
               "squash": ("squash", "squashes"), "rebase": ("rebase", "rebases"), "unknown": ("other", "others")}


def branches_merged(facts):
    """The sessions' branches merged in the digest's time: into which ref of the default branch, how,
    and how long after each was ready."""
    w = facts.window
    rows = sorted(facts.merged, key=lambda x: (x["at"], x["branch"], x["session"]["id"]))
    items, data = [], []
    for x in rows:
        s = x["session"]
        name = facts.name_of(s["id"]) if x["branch"] == s["branch"] else x["branch"]
        waited = x["at"] - x["ready"] if x["ready"] is not None else None
        items.append((Name(name), f" ({_who(s)}) at {_when(x['at'], w)}", *((" into ", Name(x["into"])) if x["into"]
                                                                             else ()),
                      f" ({x['how']})" if x["how"] else "",
                      f", {duration(waited)} after it was ready" if waited else ""))
        data.append({"session": s["id"], "name": name, "agent": s["agent"], "branch": x["branch"], "how": x["how"],
                     "into": x["into"], "commit": x["commit"], "at": _iso(x["at"]),
                     "ready": _iso(x["ready"]) if x["ready"] is not None else None,
                     "seconds": int(waited) if waited is not None else None})
    by = {how: sum(1 for x in rows if x["how"] == how) for how in merges.MERGED_HOW}
    said = ", ".join(count(n, *MERGE_WORDS[how]) for how, n in by.items() if n)
    summary = (f"{count(len(rows), 'branch', 'branches')} merged" + (f" ({said})" if said else ""),) if rows else ()
    return Section("merged", summary, _cut(items), {"count": len(rows), "by_how": by, "items": data}, False)


def overlaps_found(facts):
    """The overlaps found and resolved in the digest's time: the findings opened (for the first
    time, or again after they were resolved) and resolved, by strength."""
    w = facts.window
    rows = []
    for key, o in facts.overlaps.items():
        opened, resolves = o["opened"], o["resolved"]
        found = opened[0] if opened and (not resolves or opened[0] < resolves[0]) else None
        resolved = resolves[-1] if resolves else None
        again = opened[-1] if opened and resolved is not None and opened[-1] > resolved else None
        rows.append((min(opened[:1] + resolves[:1]), key, o["finding"], found, resolved, again))
    rows.sort(key=lambda r: (r[0], r[1]))
    items, data = [], []
    for _, key, x, found, resolved, again in rows:
        when = [f"found {_when(found, w)}" if found is not None else f"found {_stamp(x['first_seen'] / NS)}"]
        when += [f"resolved {_when(resolved, w)}"] if resolved is not None else []
        when += [f"found again {_when(again, w)}"] if again is not None else []
        items.append((*_about(x, facts), ": " + ", ".join(when)))
        data.append(dict(_finding(x, facts), found=_iso(found) if found is not None else None,
                         resolved=_iso(resolved) if resolved is not None else None,
                         found_again=_iso(again) if again is not None else None, open=x["state"] == "open"))
    new = [x for _, _, x, found, _, again in rows if found is not None or again is not None]
    by = {s: sum(1 for x in new if x["strength"] == s) for s in STRENGTHS}
    n, m = len(new), sum(1 for row in rows if row[4] is not None)
    if n:
        summary = (f"{count(n, 'overlap')} found ({_by(by)})" + (f", {m} resolved" if m else ""),)
    else:
        summary = (f"{count(m, 'overlap')} resolved",) if m else ()
    return Section("overlaps", summary, _cut(items), {"found": n, "resolved": m, "by_strength": by, "items": data},
                   False)


def _claim(n, facts):
    """(words, facts for --json) of the claim a note is about: what it claims and whose it is."""
    c = n.get("claim")
    if c is not None:
        return (["a claim on ", Name(c["target"]), " by ", Name(facts.name_of(c["session_id"]))],
                {"key": n["finding_key"], "target": c["target"], "session": c["session_id"],
                 "name": facts.name_of(c["session_id"])})
    words = "a teammate's claim" if str(n["finding_key"]).startswith("tclaim|") else "a claim" \
        if claims.from_note_key(n["finding_key"]) is not None else "a finding the record no longer has"
    return [words], {"key": n["finding_key"], "target": None, "session": None, "name": None}


def notes_delivered(facts):
    """The notes handed to their agent in the digest's time, and how many were acted on (orch stats' proxy)."""
    w = facts.window
    items, data = [], []
    for n, x, acted in facts.delivered:
        s = facts.sessions.get(n["session_id"])
        name = Name(facts.name_of(n["session_id"]))
        about, claim = (_about(x, facts), None) if x is not None else _claim(n, facts)
        items.append(("to ", name, f" ({_who(s)}) at {_when(n['delivered'] / NS, w)}, about ", *about,
                      ", acted on" if acted else ""))
        data.append({"note": n["id"], "kind": n["kind"], "session": n["session_id"], "name": str(name),
                     "delivered": _iso(n["delivered"] / NS), "acted_on": acted,
                     "finding": _finding(x, facts) if x is not None else None, "claim": claim})
    total, acted = len(facts.delivered), sum(1 for _, _, a in facts.delivered if a)
    summary = (f"{count(total, 'note')} delivered, " + (f"{acted} acted on" if acted else "none acted on"),) \
        if total else ()
    return Section("notes", summary, _cut(items), {"delivered": total, "acted_on": acted,
                                                   "acted_minutes": facts.acted_minutes, "items": data}, False)


def risks_open(facts):
    """The risks still open when the digest is made: the open medium and strong findings, each with its number."""
    w = facts.window
    items, data = [], []
    for x in facts.risks:
        number = facts.numbers.get(x["key"])
        since = x["first_seen"] / NS
        items.append((f"#{number} " if number is not None else "", *_about(x, facts), f", since {_when(since, w)}"))
        data.append(dict(_finding(x, facts), number=number, first_seen=_iso(since), last_seen=_iso(x["last_seen"] / NS)))
    by = {s: sum(1 for x in facts.risks if x["strength"] == s) for s in RISKS}
    now = " now" if facts.as_of - w.end > 3600 else ""          # a day long past: open when the digest is made
    summary = (f"{count(len(facts.risks), 'risk')} still open{now} ({_by(by)})",) if facts.risks else ()
    return Section("risks", summary, _cut(items), {"count": len(facts.risks), "by_strength": by, "items": data}, True)


def merge_plan(facts):
    """The merge plan when the digest is made: one line per open branch, in order, when two or more
    branches are open."""
    plan = facts.plan or {"branches": 0, "steps": []}
    items, data = [], []
    if plan["branches"] >= 2:
        for step in plan["steps"]:
            for b in step["branches"]:
                others = [o["name"] for o in step["branches"] if o["key"] != b["key"]]
                parts = [f"{step['step']}. ", Name(b["name"])]
                for i, name in enumerate(others):
                    parts += [", together with " if i == 0 else " and " if i == len(others) - 1 else ", ", Name(name)]
                items.append(tuple(parts) + ((" (or agree first)",) if others else ()))
                data.append({"step": step["step"], "key": b["key"], "name": b["name"], "kind": b["kind"],
                             "together_with": others})
    summary = (f"merge plan for {count(plan['branches'], 'open branch', 'open branches')}",) if data else ()
    return Section("merge_plan", summary, _cut(items), {"branches": plan["branches"] if data else 0,
                                                         "items": data}, True)


def labels_given(facts):
    """The labels given in the digest's time, each finding's latest, by verdict; never their reasons."""
    w = facts.window
    items = [(f"{verdict}: ", *_about(x, facts), f", at {_when(t, w)}") for x, verdict, t in facts.labels]
    data = [dict(_finding(x, facts), verdict=verdict, at=_iso(t)) for x, verdict, t in facts.labels]
    by = {v: sum(1 for _, verdict, _ in facts.labels if verdict == v) for v in feedback.VERDICTS}
    summary = (f"{count(len(facts.labels), 'label')} given ({_by(by)})",) if facts.labels else ()
    return Section("labels", summary, _cut(items), {"count": len(facts.labels), "by_verdict": by, "items": data}, False)


def missed_reports(facts):
    """The missed-note reports in the digest's time: when, and about which session; never their words."""
    w = facts.window
    items = [("about ", Name(facts.name_of(sid)), f" at {_when(t, w)}") for t, sid in facts.missed]
    data = [{"at": _iso(t), "session": sid, "name": facts.name_of(sid)} for t, sid in facts.missed]
    summary = (count(len(facts.missed), "missed-note report"),) if facts.missed else ()
    return Section("missed", summary, _cut(items), {"count": len(facts.missed), "items": data}, False)


SECTIONS = (sessions_worked, commits_made, branches_merged, overlaps_found, notes_delivered, risks_open, merge_plan,
            labels_given, missed_reports)


# ------------------------------------------------------------------------------- a digest
class Digest:
    """A digest made: `data`, its facts as --json prints them; text() and markdown(), its words."""

    def __init__(self, w, repos, unplaced, now):
        self.window, self.repos, self.unplaced, self.now = w, repos, unplaced, now
        self.numbered = any(item["number"] is not None for _, sections in repos for s in sections
                            if s.name == "risks" for item in s.data["items"])
        self.empty = not unplaced and not any(s.summary for _, sections in repos for s in sections)
        self.data = {
            "schema": DIGEST_SCHEMA, "as_of": _iso(now),
            "window": {"start": _iso(w.start), "end": _iso(w.end), "day": w.day.isoformat() if w.day else None},
            "repositories": [{"name": f.name, "common_dir": f.common_dir,
                              "quiet": not any(s.summary for s in sections if not s.current),
                              "sections": {s.name: s.data for s in sections}} for f, sections in repos],
            "missed_without_session": unplaced}

    def _title(self):
        w = self.window
        if w.day is not None:
            return f"Digest of {day_words(w.day)}"
        return f"Digest since {_stamp(w.start)}" if w.since else "Digest of the last 24 hours"

    def _scope(self):
        names = [f.name for f, _ in self.repos]
        if not names:
            return "no watched repository"
        return printable(names[0], MAX_NAME) if len(names) == 1 else f"the {len(names)} watched repositories"

    def _nothing(self):
        w = self.window
        when = (f"on {day_words(w.day)}" if w.day is not None else f"since {_stamp(w.start)}" if w.since
                else "in the last 24 hours")
        if not self.repos:
            return f"Nothing happened {when}: no repository is watched (orch watch in one)."
        return f"Nothing happened {when} in {self._scope()}."

    def _span(self):
        w = self.window
        if w.day is not None:
            return "from 00:00 to 24:00, local time"
        return f"from {_stamp(w.start)} to {_stamp(w.end)}, local time"

    def _blocks(self):
        """(name, nothing happened, [Section with something to say]) of the repositories with
        something to say, and the names of the others."""
        shown, quiet = [], []
        for f, sections in self.repos:
            said = [s for s in sections if s.summary]
            if said:
                shown.append((f.name, all(s.current for s in said), said))
            else:
                quiet.append(f.name)
        return shown, quiet

    def text(self):
        """The digest as orch digest prints it."""
        if self.empty:
            return self._nothing() + "\n"
        head = self._title() + (f", since {_stamp(self.window.start)}" if not self.window.since
                                and self.window.day is None else "")
        lines = [f"{head}, for {self._scope()}:"]
        shown, quiet = self._blocks()
        for name, nothing, said in shown:
            lines += ["", printable(name, MAX_NAME) + (": nothing happened." if nothing else "")]
            for s in said:
                lines.append("  " + _plain(s.summary) + ":")
                lines += ["    " + _plain(item) for item in s.items]
        if quiet:
            lines += ["", f"Nothing happened in {_listed(quiet)}."]
        if self.unplaced:
            lines += ["", f"{count(self.unplaced, 'missed-note report')} named no session the record has."]
        if self.numbered:
            lines += ["", _plain(FOOTER)]
        return "\n".join(lines) + "\n"

    def markdown(self):
        """The digest as the daily file has it."""
        lines = [f"# {self._title()}", ""]
        if self.empty:
            return "\n".join(lines + [self._nothing()]) + "\n"
        made = _local(self.now)
        lines.append(f"For {_md_text(self._scope())}, {self._span()}. Made on {day_words(made.date())} at "
                     f"{made:%H:%M}.")
        shown, quiet = self._blocks()
        for name, nothing, said in shown:
            lines += ["", f"## {_md_text(name)}"]
            if nothing:
                lines += ["", "Nothing happened."]
            for s in said:
                lines += ["", f"**{_md(s.summary)}**", ""] + [f"- {_md(item)}" for item in s.items]
        if quiet:
            lines += ["", f"Nothing happened in {_md_text(_listed(quiet))}."]
        if self.unplaced:
            lines += ["", f"{count(self.unplaced, 'missed-note report')} named no session the record has."]
        if self.numbered:
            lines += ["", _md(FOOTER)]
        return "\n".join(lines) + "\n"


def make(state, day=None, since=None, repo=None, now=None, numbered=True):
    """The digest of the local `day`, of the time from `since` (seconds) to now, or of the last 24
    hours: for every watched repository, or with `repo` for the one holding that folder.
    `numbered`: its open risks get the numbers orch findings gives (kept in the state folder);
    without, none, and nothing is written (orch ui)."""
    now = time.time() if now is None else now
    w = window(day, since, now)
    only = repository(state, repo) if repo else None
    facts, unplaced = _read(state, config.load(state), w, now, only, numbered)
    for f in facts:
        f.plan = _plan(state, f.common_dir, now)
    return Digest(w, [(f, [section(f) for section in SECTIONS]) for f in facts], unplaced, now)


def _plan(state, common_dir, now):
    """The merge plan of one repository as it is now (know.mergeplan), its callers not looked for;
    None when its branches cannot be read: a digest is made all the same."""
    from orchestraty.know import branches, mergeplan
    try:
        return mergeplan.plan(state, branches.open_branches(state, common_dir, callers=False), now)
    except Exception:                               # a folder project, a repository gone, git refusing it
        return None


def repository(state, here):
    """(common folder, name) of the git repository holding the folder `here`, else of the folder
    project the record has that holds it. Refuses outside both."""
    path = os.path.abspath(here)
    if not os.path.isdir(path):
        raise Refused(f"{path} is not a folder")
    try:
        info = gitio.worktree_info(path)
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
        inside = os.path.normcase(os.path.normpath(path))
        for r in repos:                                     # a folder project: the record keeps its folder
            top = os.path.normcase(os.path.normpath(r["common_dir"]))
            if (inside == top or inside.startswith(top.rstrip(os.sep) + os.sep)) and (
                    best is None or len(top) > len(os.path.normpath(best["common_dir"]))):
                best = r
    if best is None:
        raise Refused(f"{path} is in no git repository and no folder project the record has: run it in one, or "
                      "name one with --repo")
    return best["common_dir"], best["name"]


# ------------------------------------------------------------------------------- the daily file
def folder(state):
    """Where the coordinator writes the daily digests."""
    return os.path.join(state.root, FOLDER)


def daily_path(state, day):
    return os.path.join(folder(state), day.isoformat() + ".md")


def daily_files(state):
    """The daily digests there are, oldest first: their file names."""
    try:
        return sorted(name for name in os.listdir(folder(state)) if _DAILY.match(name))
    except OSError:
        return []


def write_daily(state, day, now=None):
    """Write the digest of the local `day` to its daily file, unless it is there already, then keep
    the last KEEP. Returns the path written, or None."""
    path = daily_path(state, day)
    if os.path.exists(path):
        return None
    text = make(state, day=day, now=now).markdown()
    state.make()
    os.makedirs(folder(state), exist_ok=True)
    tmp = path + ".orch-tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)                        # closed first: Windows replaces no open file
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    names = daily_files(state)
    for name in names[:max(0, len(names) - KEEP)]:
        try:
            os.remove(os.path.join(folder(state), name))
        except OSError:                              # another program has it open: the next day tries again
            pass
    return path


def daily(state, on, now, done, log):
    """The coordinator's part, at each of its passes: while the daily digest is `on`, write the day
    before's file at the first pass of each local day (or the first after it is turned on), unless
    it is there already. `done` is the day it saw to (None at first); returns the day seen to now."""
    if not on:
        return done
    day = day_before(now)
    if day == done:
        return done
    try:
        if write_daily(state, day, now):
            log.info("the digest of %s is written", day.isoformat())
    except Exception:                                # never in the coordinator's way: the next day tries again
        log.exception("the digest of %s was not written", day.isoformat())
    return day


def switch_lines(state, on):
    """What orch config digest on|off says after the change."""
    if on:
        return [f"The coordinator writes the day before's digest to {folder(state)}, as YYYY-MM-DD.md, at its first "
                f"pass after midnight, and keeps the last {KEEP}. orch digest shows one at any time."]
    return ["No daily digest is written from now on; the files written stay. orch digest shows one at any time."]


def doctor_line(state):
    """What orch doctor says while the daily digest is on."""
    names = daily_files(state)
    latest = f"the latest is {names[-1]}" if names else "none written yet"
    return (f"daily digest: on; the coordinator writes the day before's to {folder(state)} at its first pass after "
            f"midnight and keeps the last {KEEP} ({latest})")
