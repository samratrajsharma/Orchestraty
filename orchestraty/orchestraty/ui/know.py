"""The dashboard's explanations, for orch ui's Why section and a session's timeline: why a finding
was found, as orch why says it (know/why.py), and what a session did in time order, as orch trail
--session tells it (know/trail.py).

| Request                                    | Answer                                                    |
|--------------------------------------------|-----------------------------------------------------------|
| GET /api/why/<key>                         | the finding's facts, as orch why --json gives them        |
| GET /api/trail?session=<id>&since=<time>   | the session's facts and its story in time order, as orch  |
|                                            | trail --session --json gives them; since: a UTC time      |
|                                            | (ISO 8601) or seconds since the epoch, else all of it     |

server.py routes both here, under its own rules: the link and its cookie, this computer only, and
JSON with a schema, an ETag (an unchanged answer gets a 304) and no-store. Both read the record
read-only, as ui.data does, and write nothing: a finding gets no number here (orch why gives one in
a terminal, kept in finding-numbers.json). Neither carries a task line or a label's reason: the
dashboard shows task lines on the team card alone, and a finding's label by its verdict. A
teammate's branch has no timeline while team sync is off for its repository, as it has no view.
"""
import calendar
import re
import time

from orchestraty import config, sessionkinds
from orchestraty.feedback import Refused
from orchestraty.know import trail, why
from orchestraty.ui import data

_ISO = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d{1,9})?Z")


def _err(message):
    return {"schema": data.SCHEMA, "error": message}


def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def why_answer(state, key, now=None):
    """(status, payload) for GET /api/why/<key>: {"schema", "as_of", "key", "why"}, `why` being the
    finding as orch why --json gives it; 404 for a key the record has no finding under."""
    now = time.time() if now is None else now
    found = why.explain(state, key, now)
    if found is None:
        return 404, _err("no such finding")
    return 200, {"schema": data.SCHEMA, "as_of": _iso(now), "key": key, "why": found}


def since_of(text, now):
    """Seconds since the epoch from a query's `since`: a UTC time (ISO 8601, as the dashboard gives
    times) or a number of seconds; None for none. Raises ValueError for anything else, or a time
    after now."""
    if text is None or text == "":
        return None
    m = _ISO.fullmatch(text)
    if m:
        seconds = float(calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")))
    elif re.fullmatch(r"\d{1,12}(\.\d+)?", text):
        seconds = float(text)
    else:
        raise ValueError("since must be a UTC time (2026-12-27T10:00:00Z) or seconds since the epoch")
    if seconds > now:
        raise ValueError("since names a time after now")
    return seconds


def trail_answer(state, query, now=None):
    """(status, payload) for GET /api/trail?session=<id>&since=<time>: {"schema", "as_of", "trail"},
    `trail` being the session's story as orch trail --session --json gives it."""
    now = time.time() if now is None else now
    ref = (query.get("session") or "").strip()
    if not ref:
        return 400, _err("session must name a session: its id, or the start of it")
    try:
        since = since_of(query.get("since"), now)
    except ValueError as exc:
        return 400, _err(str(exc))
    try:
        told = trail.story(state, ref, since=since, now=now, with_lines=False)
    except Refused:
        return 404, _err("no such session")
    if not _shown(state, told["session"], told["repository"]):
        return 404, _err("no such session")
    return 200, {"schema": data.SCHEMA, "as_of": _iso(now), "trail": told}


def _shown(state, session, repository):
    """Whether the dashboard shows this session: a teammate's branch only while team sync is on
    for its repository, as the session's own view and the status hide it otherwise."""
    if session["agent"] != sessionkinds.TEAM:
        return True
    return data._team_active(state, config.load(state), (repository or {}).get("common_dir"))
