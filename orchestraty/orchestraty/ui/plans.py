"""The dashboard's plans, for orch ui's Review, Merge plan and Digest views: which open branches to
review first (know/review.py), the order to merge them in with the check after each step
(know/mergeplan.py), and the digest of a day (know/digest.py). They show; nothing here decides,
merges, rebases or runs a check.

| Request                    | Answer                                                              |
|----------------------------|---------------------------------------------------------------------|
| GET /api/review            | orch review --json of each watched git repository the record has    |
| GET /api/merge-plan        | orch merge-plan --json of each of them                              |
| GET /api/digest?day=       | the digest of that local day (YYYY-MM-DD; default: today) in its    |
|                            | own words, with orch digest --day --json's facts, and the days the  |
|                            | view offers: today and the seven before                             |

The repositories are the dashboard's: the watched ones, in its order, that the record has and that
are git repositories (a folder project has no branches). One whose branches cannot be read is in
the answer with what was refused (`error`), and the others as they are. server.py routes these here
under its own rules: the link and its cookie, this computer only, and JSON with a schema, an ETag
(an unchanged answer gets a 304) and no-store. They read the record and git as the commands do:
the git reads run in a scratch repository in the state folder, removed when the answer is made, as
orch review's do, and the digest's open risks get no number here (orch digest gives them in a
terminal, kept in finding-numbers.json), so nothing else is written.
"""
import time
from datetime import timedelta

from orchestraty import config, status
from orchestraty.coordinator.record import repo_key, repo_name
from orchestraty.delivery.notes import printable
from orchestraty.feedback import Refused
from orchestraty.know import digest, mergeplan, review
from orchestraty.ui import data

DAYS = 7                        # the days before today the Digest view offers


def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def repositories(state):
    """(common folder, name) of each watched git repository the record has, as the dashboard names
    them (orch status --json) and in its order."""
    with data._record(state) as record:
        known = {r["key"]: r["common_dir"] for r in record.repos()} if record else {}
    return [(common_dir, repo_name(common_dir))
            for common_dir in config.watched(config.load(state), list(known.values()))
            if repo_key(common_dir) in known and status.project_kind(common_dir) == "git"]


def _each(state, build, now):
    """[build's answer] for each repository, its folder as the dashboard names it (git may name the
    same one another way), or the repository and why it could not be read."""
    out = []
    for common_dir, name in repositories(state):
        try:
            got = build(state, data._main_worktree(common_dir), now)
            out.append(dict(got, repository=dict(got["repository"], common_dir=common_dir)))
        except Refused as exc:
            out.append({"repository": {"name": name, "common_dir": common_dir}, "error": str(exc)})
        except Exception as exc:                    # git or the engine failing on one: the others are shown
            out.append({"repository": {"name": name, "common_dir": common_dir},
                        "error": f"the branches of {name} cannot be read ({type(exc).__name__})"})
    return out


def review_answer(state, now=None):
    """(status, payload) for GET /api/review: {"schema", "as_of", "repositories"}, each as orch
    review --json gives it, its branches highest review risk first."""
    now = time.time() if now is None else now
    return 200, {"schema": data.SCHEMA, "as_of": _iso(now), "repositories": _each(state, review.collect, now)}


def plan_answer(state, now=None):
    """(status, payload) for GET /api/merge-plan: {"schema", "as_of", "repositories"}, each as orch
    merge-plan --json gives it: its steps in order, each with its check."""
    now = time.time() if now is None else now
    return 200, {"schema": data.SCHEMA, "as_of": _iso(now), "repositories": _each(state, mergeplan.collect, now)}


def digest_answer(state, query, now=None):
    """(status, payload) for GET /api/digest?day=YYYY-MM-DD (default: today): {"schema", "as_of",
    "day", "days", "title", "empty", "nothing", "repositories", "unplaced", "digest"}.
    `repositories` holds what orch digest says of each, in its words: its sections, each a summary
    and items, a line being parts ({"text", "name"}: a name from the record, or a command, is shown
    as code); `digest` is orch digest --day --json, with no numbers."""
    now = time.time() if now is None else now
    today = digest.today(now)
    asked = (query.get("day") or "").strip()
    try:
        day = digest.parse_day(asked) if asked else today
    except Refused:
        return 400, {"schema": data.SCHEMA, "error": "day must be a date as YYYY-MM-DD"}
    if day > today:
        return 400, {"schema": data.SCHEMA, "error": f"day names a day after today ({today.isoformat()})"}
    made = digest.make(state, day=day, now=now, numbered=False)
    shown = []
    for f, sections in made.repos:
        said = [s for s in sections if s.summary]
        shown.append({"name": f.name, "common_dir": f.common_dir, "quiet": not said,
                      "nothing": bool(said) and all(s.current for s in said),
                      "sections": [{"name": s.name, "current": s.current, "summary": _parts(s.summary),
                                    "items": [_parts(item) for item in s.items]} for s in said]})
    return 200, {"schema": data.SCHEMA, "as_of": _iso(now), "day": day.isoformat(),
                 "days": [(today - timedelta(days=n)).isoformat() for n in range(DAYS + 1)],
                 "title": "Digest of " + digest.day_words(day), "empty": made.empty,
                 "nothing": made.text().strip() if made.empty else "", "repositories": shown,
                 "unplaced": made.unplaced or 0, "digest": made.data}


def _parts(parts):
    return [{"text": printable(p or "?", digest.MAX_NAME) if isinstance(p, digest.Name) else str(p),
             "name": isinstance(p, digest.Name)} for p in parts]
