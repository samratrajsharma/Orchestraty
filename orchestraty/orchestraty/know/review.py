"""What to review first: a repository's open branches (know/branches.py), highest review risk first,
each with the facts that put it there.

A branch's review risk is a fixed formula of facts about its code, never about people:

    10 for each breaking change it makes (a removed function or class counts)
  +  2 for each place in the repository that calls a function or class with a breaking change
  +  1 for each place that calls another function or class it changes
  +  4 for each changed function or method that no test calls
  +  6, 3 or 1 for each open finding it shares with another open branch: strong, medium or weak
  +  5 for each open branch based on it
  +  1 for each full 100 lines it changes, added and removed, from its base to its tip

Ties go to the branch whose last change is oldest, then by name. Nothing is run, no tests and no
together check: the record and git are read, and neither is changed.
"""
import calendar
import os
import time
from collections import Counter

from orchestraty import gitio, sessionkinds
from orchestraty.coordinator.record import Record, repo_name
from orchestraty.delivery import notes
from orchestraty.feedback import Refused

REVIEW_SCHEMA = 1
FORMULA = (
    ("breaking", 10, "each breaking change it makes (a removed function or class counts)"),
    ("breaking_callers", 2, "each place in the repository that calls a function or class with a breaking change"),
    ("other_callers", 1, "each place that calls another function or class it changes"),
    ("untested", 4, "each changed function or method that no test calls"),
    ("shared_strong", 6, "each strong open finding it shares with another open branch"),
    ("shared_medium", 3, "each medium open finding it shares with another open branch"),
    ("shared_weak", 1, "each weak open finding it shares with another open branch"),
    ("based_on_it", 5, "each open branch based on it"),
    ("hundred_lines", 1, "each full 100 lines it changes, added and removed, from its base to its tip"),
)
FORMULA_LINE = ("risk = 10 per breaking change + 2 per place calling one + 1 per place calling other code it "
                "changes + 4 per changed function no test calls + 6, 3 or 1 per strong, medium or weak finding "
                "shared with another open branch + 5 per open branch based on it + 1 per 100 lines changed. "
                "Ties: the oldest last change first, then by name.")
STRENGTHS = ("strong", "medium", "weak")


def collect(state, folder, now=None):
    """Which open branches of the repository holding `folder` to review first, and why: {"schema",
    "as_of", "repository", "defaults", "formula", "branches", "unread"}, the branches highest risk
    first. Raises Refused when `folder` is in no git repository the record has."""
    from orchestraty.know import branches
    now = time.time() if now is None else now
    common_dir = _repository(state, folder)
    try:
        facts = branches.open_branches(state, common_dir)
    except (gitio.GitError, gitio.UntrustedRepositoryError, OSError) as exc:
        raise Refused(f"the branches of {repo_name(common_dir)} cannot be read: {exc}") from None
    names = {b["key"]: b["name"] for b in facts["branches"]}
    scored = []
    for b in facts["branches"]:
        counts = _counts(b)
        parts = [{"fact": fact, "count": counts[fact], "points": counts[fact] * weight} for fact, weight, _ in FORMULA]
        scored.append((sum(p["points"] for p in parts), b, counts, parts))
    scored.sort(key=lambda t: (-t[0], t[1]["last_change"], t[1]["name"], t[1]["key"]))
    out = []
    for rank, (score, b, counts, parts) in enumerate(scored, 1):
        out.append({
            "rank": rank, "key": b["key"], "kind": b["kind"], "name": b["name"], "branch": b["branch"],
            "sessions": b["sessions"], "agents": b["agents"], "live": b["live"], "tip": b["tip"], "base": b["base"],
            "last_change": _iso(b["last_change"]) if b["last_change"] else None, "risk": score, "parts": parts,
            "why": _why(b, counts, names),
            "size": b["size"], "files": [{"path": p, "status": s} for p, s in b["files"].items()],
            "symbols": b["symbols"], "untested": b["untested"],
            "shared": [dict(f, **{"with": [{"key": k, "name": names[k]} for k in f["with"]]}) for f in b["shared"]],
            "parent": {"key": b["parent"], "name": names[b["parent"]]} if b["parent"] else None,
            "children": [{"key": k, "name": names[k]} for k in b["children"]], "unread": b["unread"]})
    return {"schema": REVIEW_SCHEMA, "as_of": _iso(now), "repository": facts["repository"],
            "defaults": facts["defaults"],
            "formula": [{"fact": fact, "points": weight, "for": words} for fact, weight, words in FORMULA],
            "branches": out, "unread": facts["unread"]}


def render(data):
    """orch review's text: each open branch, highest risk first, with the facts that put it there."""
    repo = notes.printable(data["repository"]["name"], 80)
    default = notes.printable(data["defaults"][0]["name"], 80) if data["defaults"] else "the default branch"
    lines = []
    if not data["branches"]:
        lines.append(f"No open branches in {repo}: no session's branch has work that is not on {default} yet.")
    else:
        lines.append(f"Open branches in {repo}, highest review risk first (the default branch: {default}):")
        for b in data["branches"]:
            lines += ["", f"{b['rank']}. {b['name']}  risk {b['risk']}", f"   {b['why']}"]
            if b["parent"]:
                lines.append(f"   based on {b['parent']['name']}: review that first")
            size = b["size"]
            when = (time.strftime("%Y-%m-%d %H:%M", time.localtime(calendar.timegm(
                time.strptime(b["last_change"], "%Y-%m-%dT%H:%M:%SZ")))) if b["last_change"] else "unknown")
            lines.append(f"   tip {b['tip'][:8]}, base {b['base'][:8] or 'none'}; {_n(size['files'], 'file')}, "
                         f"+{size['added']} -{size['removed']} lines; last change {when}; {_agents(b)}")
            if b["unread"]:
                lines.append("   not read: " + "; ".join(b["unread"]))
        lines += ["", FORMULA_LINE]
    for u in data["unread"]:
        lines.append(f"Not read: {u['name']} ({u['why']}).")
    return "\n".join(lines) + "\n"


def _repository(state, folder):
    """The git folder of the repository holding `folder`, which the record must have."""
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
    return info["common_dir"]


def _counts(b):
    """The facts the formula counts, for one branch."""
    breaking = [s for s in b["symbols"] if s["contract"] == "breaking"]
    shared = Counter(f["strength"] for f in b["shared"])
    return {"breaking": len(breaking), "breaking_callers": sum(s["callers"] for s in breaking),
            "other_callers": sum(s["callers"] for s in b["symbols"] if s["contract"] != "breaking"),
            "untested": len(b["untested"]), "shared_strong": shared["strong"], "shared_medium": shared["medium"],
            "shared_weak": shared["weak"], "based_on_it": len(b["children"]),
            "hundred_lines": (b["size"]["added"] + b["size"]["removed"]) // 100}


def _why(b, counts, names):
    """The facts that put a branch where it is, in the formula's order, in words."""
    out = []
    if counts["breaking"]:
        callers = counts["breaking_callers"]
        with_callers = _n(callers, "caller") if callers else "no callers"
        out.append(f"{_n(counts['breaking'], 'breaking change')} with {with_callers}")
    meets = {}
    for f in b["shared"]:
        for key in f["with"]:
            meets.setdefault(key, []).append(f)
    for key, found in sorted(meets.items(), key=lambda kv: (names[kv[0]], kv[0])):
        strongest = min((f["strength"] for f in found), key=lambda s: STRENGTHS.index(s) if s in STRENGTHS else 3)
        out.append(f"overlaps {names[key]} on {_join(sorted({_what(f) for f in found}))} ({strongest})")
    if counts["untested"]:
        out.append(f"{_n(counts['untested'], 'changed function')} no test calls")
    if b["children"]:
        kids = [names[k] for k in b["children"]]
        out.append(f"{_join(kids)} {'is' if len(kids) == 1 else 'are'} based on it")
    if counts["other_callers"]:
        out.append(f"{_n(counts['other_callers'], 'caller')} of the other code it changes")
    if counts["hundred_lines"]:
        out.append(f"{b['size']['added'] + b['size']['removed']} lines changed")
    return "; ".join(out) or "nothing the formula counts: no breaking change, shared finding or untested function"


def _what(f):
    if f["rule"] == "W1":
        return "the same folder"                    # two sessions working in one folder
    if f["symbol"]:
        return notes.clean(f["symbol"].split("::", 1)[-1], 80) + "()"
    return notes.clean(f["file"], 120) if f["file"] else "a file"


def _agents(b):
    if b["kind"] == sessionkinds.CLOUD:
        return "a cloud agent's branch"
    names = [notes.AGENTS.get(a, notes.clean(a, 40)) for a in b["agents"]]
    if b["kind"] == sessionkinds.TEAM:
        return "a teammate's branch" + (f" ({', '.join(names)})" if names else "")
    return ", ".join(names) + f" ({_n(len(b['sessions']), 'session')})"


def _n(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def _join(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))
