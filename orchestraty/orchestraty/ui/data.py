"""What the dashboard shows, read from the state folder without changing it.

Each function takes a ``State`` and returns a dict ready for JSON, with a ``schema`` number.
The record is opened read-only (``Record(path, readonly=True)``) for each call, and only when
it exists, since opening a missing one would create it: the coordinator stays its only
writer. The record keeps times in nanoseconds since the epoch; they are given here in ISO
8601, in UTC, to the millisecond. A note's time to awareness is ``written - cause_ts``: from
the event that caused it to the note being ready in its slot for the agent.
"""
import json
import os
import statistics
import time
from contextlib import contextmanager

from orchestraty import __version__, claims, config, connections, installed_version, sessionkinds, status, team
from orchestraty.coordinator.record import Record, repo_name
from orchestraty.delivery import slots
from orchestraty.delivery.deliver import TEAM_CLAIM

SCHEMA = 1
NS = 1_000_000_000
EVENT_LIMIT = 200
NOTE_LIMIT = 1000                  # notes listed at most, newest first; the summary counts them all
NOTE_KINDS = ("edit", "next", "stop", "wake")
NOTE_STATES = ("pending", "written", "delivered", "withdrawn")
FINDING_STATES = {"open": ("open",), "resolved": ("resolved",), "all": None}
MAX_PUSH_LINE = 2000               # bytes, as much as the hook script prints at push
_STRENGTH = {"strong": 0, "medium": 1, "weak": 2}


@contextmanager
def _record(state):
    """The record, read-only, or None while there is none."""
    if not os.path.isfile(state.record):
        yield None
        return
    record = Record(state.record, readonly=True)
    try:
        yield record
    finally:
        record.close()


def iso(ns):
    """A time in nanoseconds as ISO 8601 in UTC, to the millisecond; None when not known."""
    if ns is None:
        return None
    seconds, rest = divmod(int(ns), NS)
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + ".%03dZ" % (rest // 1_000_000)
    except (OSError, OverflowError, ValueError):
        return None


def awareness_ms(note):
    """A note's time to awareness in milliseconds, or None when it was never written."""
    if note.get("written") is None or note.get("cause_ts") is None:
        return None
    return round((note["written"] - note["cause_ts"]) / 1e6, 1)


def _shell(path):
    """A path as it is typed in this system's usual shell: as it is when it is plain, else
    in single quotes, which PowerShell and POSIX shells both take literally."""
    safe = "_-./:\\" if os.name == "nt" else "_-./:"
    if path and all((c.isascii() and c.isalnum()) or c in safe for c in path):
        return path
    if os.name == "nt":
        return "'" + path.replace("'", "''") + "'"
    return "'" + path.replace("'", "'\\''") + "'"


def _order(f):
    return (_STRENGTH.get(f["strength"], 9), f["rule"], f["key"])


def _who(s, rows=None):
    """How the page names a session, and where it stands; a teammate's branch also with who
    works on it (`rows`: its team_sessions row by session id)."""
    out = {"id": s["id"], "agent": s["agent"], "worktree": s["worktree"], "branch": s["branch"],
           "state": s["state"], "turn": s["turn"], "note": s["note"]}
    if s["agent"] == sessionkinds.TEAM:
        row = (rows or {}).get(s["id"]) or {}
        out.update(people=list(row.get("people") or []), own=bool(row.get("own")))
    return out


def _team_rows(record):
    return {r["session_id"]: r for r in record.team_sessions()}


def _facts(s, repo, now):
    """A session's row, with the fields orch status --json gives a session."""
    return {"id": s["id"], "agent": s["agent"], "worktree": s["worktree"], "cwd": s["cwd"], "branch": s["branch"],
            "base_commit": s["base_commit"], "base_guessed": bool(s["base_guessed"]), "state": s["state"],
            "turn": s["turn"], "note": s["note"], "started": iso(s["started"]), "last_event": iso(s["last_seen"]),
            "seconds_since_last_event": max(0, int(now - s["last_seen"] / NS)),
            "repository": {"name": (repo or {}).get("name", ""), "common_dir": (repo or {}).get("common_dir", "")}}


def _heard_with(notes):
    """{(finding key, session id): kind} of the note through which a session heard a finding:
    the one a hook took, which has a delivery time. The finding's other notes for that session
    then count as delivered too, with no time of their own."""
    out = {}
    for n in notes:
        if n["state"] == "delivered" and n["delivered"] is not None:
            out.setdefault((n["finding_key"], n["session_id"]), n["kind"])
    return out


def _note(n, findings, heard, team_repos=None, known_claims=None):
    f = findings.get(n["finding_key"]) or {}
    out = {"id": n["id"], "finding_key": n["finding_key"], "rule": f.get("rule") or n["finding_key"].split("|")[0],
           "strength": f.get("strength", ""), "symbol": f.get("symbol", ""), "file": f.get("file", ""),
           "session_id": n["session_id"], "kind": n["kind"], "state": n["state"], "slot": n["slot"],
           "text": n["text"], "created": iso(n["created"]), "cause": iso(n["cause_ts"]), "written": iso(n["written"]),
           "delivered": iso(n["delivered"]), "time_to_awareness_ms": awareness_ms(n), "heard_with": None}
    if n["state"] == "delivered" and n["delivered"] is None:
        out["heard_with"] = heard.get((n["finding_key"], n["session_id"]))
    repo = (team_repos or {}).get(n["id"])
    if repo is not None:
        out.update(origin="team", repository={"name": repo["name"], "common_dir": repo["common_dir"]})
    if known_claims and (claim := known_claims.get(claims.from_note_key(n["finding_key"]))):
        out["claim"] = {field: claim[field] for field in ("id", "kind", "target")}
    return out


def _team_active(state, cfg, repo):
    if not repo or not config.is_watched(cfg, repo) or not team.settings(cfg, repo)["on"]:
        return False
    from orchestraty.team.commands import effective_for
    return effective_for(state, repo, cfg)[-1].sync_on()


def _activity(state, cfg, notes, findings, sessions, repos):
    """Keep local activity as it was. Show cached teammate work only while its repo can sync."""
    team_sessions = {s["id"]: s["repo_id"] for s in sessions if s["agent"] == sessionkinds.TEAM}
    team_findings = {f["key"]: f["repo_id"] for f in findings.values()
                     if any(s in team_sessions for s in (*f["sessions"], f["changer"], f["receiver"]))}
    session_repos = {s["id"]: s["repo_id"] for s in sessions}
    team_notes = {}
    for n in notes:
        key = n["finding_key"]
        if key in team_findings:
            team_notes[n["id"]] = team_findings[key]
        elif key.startswith(TEAM_CLAIM):
            team_notes[n["id"]] = session_repos.get(n["session_id"])
    active = {rid for rid in set(team_sessions.values()) | set(team_notes.values())
              if _team_active(state, cfg, repos.get(rid, {}).get("common_dir"))}
    return ([n for n in notes if n["id"] not in team_notes or team_notes[n["id"]] in active],
            [s for s in sessions if s["id"] not in team_sessions or s["repo_id"] in active],
            {nid: repos[rid] for nid, rid in team_notes.items() if rid in active})


def _labels(record):
    """{finding key: {verdict, why, at}}: the user's latest word on each finding (orch label)."""
    out = {}
    for row in record.labels():                        # oldest first: the latest wins
        out[row["finding_key"]] = {"verdict": row["verdict"], "why": row["why"], "at": iso(row["ts"])}
    return out


def _finding(f, repos, notes, findings, heard, labels=None):
    repo = repos.get(f["repo_id"]) or {}
    return {"key": f["key"], "rule": f["rule"], "strength": f["strength"], "symbol": f["symbol"], "file": f["file"],
            "changer": f["changer"], "receiver": f["receiver"], "sessions": f["sessions"], "detail": f["detail"],
            "latent": bool(f["detail"].get("latent")), "state": f["state"], "first_seen": iso(f["first_seen"]),
            "last_seen": iso(f["last_seen"]), "resolved": iso(f["resolved"]),
            "repository": {"name": repo.get("name", ""), "common_dir": repo.get("common_dir", "")},
            "label": (labels or {}).get(f["key"]), "notes": [_note(n, findings, heard) for n in notes]}


def _caused_by(f, session_id):
    """Whether the notes of finding `f` come from that session's changes."""
    if f is None:
        return False
    if f["rule"] in ("O3", "O4", "O6"):
        return f["changer"] == session_id
    return session_id in f["sessions"]                 # O1, O2: the changes of both sessions


def _event(e):
    try:
        detail = json.loads(e["detail"]) if e["detail"] else {}
    except ValueError:
        detail = {}
    if not isinstance(detail, dict):
        detail = {}
    return {"id": e["id"], "ts": iso(e["ts"]), "event": e["event"], "tool_name": e["tool_name"],
            "file_path": e["file_path"], "took": detail.get("took"), "source": detail.get("source"),
            "reason": detail.get("reason")}


def _main_worktree(common_dir):
    path = os.path.normpath(common_dir)
    return os.path.dirname(path) if os.path.basename(path).lower() == ".git" else path


# --------------------------------------------------------------------------------------- #
# The payloads
# --------------------------------------------------------------------------------------- #
def status_payload(state, include_ended=False, demo=False):
    """orch status --json for the page, with team work hidden where sync has stopped."""
    data = status.collect(state, include_ended=include_ended, with_lines=True)     # the page is for the person
    for repo in data["repositories"]:
        sharing = repo.get("team")
        if sharing and not sharing["on"]:
            del repo["team"]
        elif sharing and not sharing["policy"]["sync"]:
            sharing.update(sessions=[], writers=[])
    data["ui"] = {"version": __version__, "installed": installed_version(), "demo": bool(demo)}
    cfg = config.load(state)
    data["connections"] = [] if demo else connections.summary(state, cfg)
    data["tracking"] = {"all": cfg["watch_all"], "excluded": cfg["exclude"]}
    return data


def session_payload(state, session_id, now=None):
    """One session: its row and changes, the notes it received, the notes its changes caused
    for other sessions, its last events (latest first) and its worktree's push line. None when
    the record has no such session."""
    now = time.time() if now is None else now
    with _record(state) as record:
        s = record.session(session_id) if record else None
        if s is None:
            return None
        files, unattributed, symbols = record.changes(session_id)
        notes = record.notes()
        findings = {f["key"]: f for f in record.findings(states=None)}
        events = record.recent_events(session_id, EVENT_LIMIT)
        repos = {r["id"]: r for r in record.repos()}
        everyone = record.sessions()
        rows = _team_rows(record)
        team_claims = (record.team_planned(active_at=int(now * NS), session_id=session_id)
                       if s["agent"] == sessionkinds.TEAM else ())
        known_claims = {claim["id"]: claim for claim in record.claims()}
    cfg = config.load(state)
    notes, everyone, team_repos = _activity(state, cfg, notes, findings, everyone, repos)
    facts = _facts(s, repos.get(s["repo_id"]), now)
    if s["agent"] == sessionkinds.TEAM:
        if not any(x["id"] == session_id for x in everyone):
            return None
        from orchestraty.team import view
        facts["team"] = view.session_team(rows.get(session_id), with_lines=True, claims=team_claims)
    heard = _heard_with(notes)
    received = [n for n in notes if n["session_id"] == session_id]
    caused = [n for n in notes if n["session_id"] != session_id and _caused_by(findings.get(n["finding_key"]), session_id)]
    changers = {f["changer"] for f in findings.values() if f["rule"] == "O6" and f["state"] == "open"}
    key = slots.file_key(s["worktree"]) + ".txt" if s["worktree"] else None
    push = [p for p in push_lines(state, everyone, changers) if p["name"] == key]
    return {"schema": SCHEMA, "session": facts,
            "changes": {"files": files, "unattributed": unattributed, "symbols": symbols},
            "notes_received": [_note(n, findings, heard, team_repos, known_claims) for n in reversed(received)],
            "notes_caused": [_note(n, findings, heard, team_repos) for n in reversed(caused)],
            "events": [_event(e) for e in events], "push": push[0] if push else None,
            "sessions": {x["id"]: _who(x, rows) for x in everyone if x["repo_id"] == s["repo_id"]}}


def findings_payload(state, which="open"):
    """The findings in one state ("open", "resolved" or "all"), strongest first, each with its
    detail, the notes made for it and the user's latest label (None when there is none)."""
    with _record(state) as record:
        if record is None:
            return {"schema": SCHEMA, "state": which, "findings": [], "sessions": {}}
        found = record.findings(states=FINDING_STATES[which])
        notes = record.notes()
        repos = {r["id"]: r for r in record.repos()}
        sessions = record.sessions()
        labels = _labels(record)
        rows = _team_rows(record)
    heard = _heard_with(notes)
    by_key = {}
    for n in notes:
        by_key.setdefault(n["finding_key"], []).append(n)
    known = {f["key"]: f for f in found}
    return {"schema": SCHEMA, "state": which,
            "findings": [_finding(f, repos, by_key.get(f["key"], []), known, heard, labels)
                         for f in sorted(found, key=_order)],
            "sessions": {s["id"]: _who(s, rows) for s in sessions}}


def finding_payload(state, key):
    """One finding with its notes and the sessions it names, or None."""
    with _record(state) as record:
        f = record.finding(key) if record else None
        if f is None:
            return None
        notes = record.notes(finding_key=key)
        repos = {r["id"]: r for r in record.repos()}
        named = set(f["sessions"]) | {f["changer"], f["receiver"]} | {n["session_id"] for n in notes}
        sessions = {s["id"]: _who(s, _team_rows(record)) for s in record.sessions() if s["id"] in named}
        labels = _labels(record)
    return {"schema": SCHEMA, "finding": _finding(f, repos, notes, {key: f}, _heard_with(notes), labels),
            "sessions": sessions}


def notes_payload(state, session=None, kind=None, note_state=None, limit=NOTE_LIMIT):
    """Every note, newest first, filtered by receiving session, kind and state, with the median
    time to awareness of the delivered ones."""
    notes, findings, sessions, rows, repos, known_claims = [], {}, [], {}, {}, {}
    with _record(state) as record:
        if record is not None:
            notes = record.notes()
            findings = {f["key"]: f for f in record.findings(states=None)}
            sessions = record.sessions()
            rows = _team_rows(record)
            repos = {r["id"]: r for r in record.repos()}
            known_claims = {claim["id"]: claim for claim in record.claims()}
    notes, sessions, team_repos = _activity(state, config.load(state), notes, findings, sessions, repos)
    heard = _heard_with(notes)
    picked = [n for n in notes if (session is None or n["session_id"] == session)
              and (kind is None or n["kind"] == kind) and (note_state is None or n["state"] == note_state)]
    delivered = [n for n in picked if n["state"] == "delivered"]
    measured = [ms for ms in (awareness_ms(n) for n in delivered) if ms is not None]
    picked.reverse()
    return {"schema": SCHEMA, "filters": {"session": session, "kind": kind, "state": note_state},
            "notes": [_note(n, findings, heard, team_repos, known_claims) for n in picked[:limit]], "total": len(picked),
            "summary": {"delivered": len(delivered), "measured": len(measured),
                        "median_ms": round(statistics.median(measured), 1) if measured else None},
            "sessions": {s["id"]: _who(s, rows) for s in sessions}, "kinds": list(NOTE_KINDS),
            "states": list(NOTE_STATES)}


def push_lines(state, sessions, changers=()):
    """[{name, line, worktree, session, sessions, modified}] for each <state>/push/<worktree
    key>.txt. A line belongs to the worktree whose key names its file; its session is the live
    one there whose change it is, else the latest one there."""
    folder = os.path.join(state.root, "push")
    try:
        names = sorted(n for n in os.listdir(folder) if n.endswith(".txt"))
    except OSError:
        return []
    owners = {}
    for s in sessions:
        if s["worktree"]:
            owners.setdefault(slots.file_key(s["worktree"]) + ".txt", []).append(s)
    out = []
    for name in names:
        path = os.path.join(folder, name)
        try:
            with open(path, "rb") as fh:
                line = fh.read(MAX_PUSH_LINE).decode("utf-8", "replace").strip()
            modified = os.stat(path).st_mtime_ns
        except OSError:
            continue                                   # removed meanwhile
        here = sorted(owners.get(name, []),
                      key=lambda s: (s["state"] != "live", s["id"] not in changers, -s["last_seen"], s["id"]))
        out.append({"name": name, "line": line, "worktree": here[0]["worktree"] if here else None,
                    "session": here[0]["id"] if here else None, "sessions": [s["id"] for s in here],
                    "modified": iso(modified)})
    return out


def push_payload(state):
    """The push lines waiting in <state>/push/, with the worktree and session of each."""
    sessions, changers = [], set()
    with _record(state) as record:
        if record is not None:
            sessions = record.sessions()
            changers = {f["changer"] for f in record.findings() if f["rule"] == "O6"}
    return {"schema": SCHEMA, "push": push_lines(state, sessions, changers)}


def health_payload(state, demo=False):
    """Whether the coordinator is running (with its pid, version and start, as orch status
    reads them), whether the record exists, and where the state folder is."""
    return {"schema": SCHEMA, "coordinator": status.collect(state)["coordinator"],
            "record": {"exists": os.path.isfile(state.record), "path": state.record}, "state": state.root,
            "ui": {"version": __version__, "installed": installed_version(), "demo": bool(demo)}}


def _team_config(state, cfg, common_dir):
    """Sharing settings as last fetched, with the people file's handles only."""
    from orchestraty import gitio, remote
    from orchestraty.team import commands, people, view
    chosen, shadow, _, _, active = commands.effective_for(state, common_dir, cfg)
    off = active.off()
    try:
        folks = view.people_in_force(shadow, chosen["remote"])
    except (gitio.GitError, remote.ShadowBroken, people.Error):
        folks = None
    return {"remote": chosen["remote"], "enabled": off is None, "visibility": active.visibility,
            "share": {"claims": active.claims, "task": active.task, "unpushed": active.unpushed, "activity": active.activity,
                      "commits": active.commits},
            "people": sorted(p.handle for p in folks or ()), "unlisted": active.unlisted, "reason": off[0] if off else ""}


def config_payload(state):
    """The steer and wake switches, the watched repositories with the commands that watch and
    unwatch each, effective team sharing settings where on, and the state folder."""
    cfg = config.load(state)
    repos = []
    known = {}
    if cfg["watch_all"] and team.any_on(cfg):
        with _record(state) as record:
            known = {r["key"]: r["common_dir"] for r in record.repos()} if record else {}
        known = {key: known.get(key, key) for key in cfg["team"] if team.settings(cfg, key)["on"]}
    for common_dir in config.watched(cfg, known.values()):
        folder = _main_worktree(common_dir)
        if not os.path.isdir(folder):
            folder = common_dir
        repo = {"name": repo_name(common_dir), "common_dir": common_dir, "folder": folder,
                "watch": "orch watch " + _shell(folder), "unwatch": "orch unwatch " + _shell(folder)}
        if team.settings(cfg, common_dir)["on"]:
            repo["team"] = _team_config(state, cfg, common_dir)
        repos.append(repo)
    return {"schema": SCHEMA, "steer": cfg["steer"], "wake": cfg["wake"], "track": cfg["watch_all"], "repos": repos,
            "state": state.root,
            "settings": cfg["settings"], "commands": {"init": "orch init", "restore": "orch restore"}}
