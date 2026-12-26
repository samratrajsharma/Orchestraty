"""Notes: what an agent is told, built from templates over structured fields only.

Every value placed in a note is an identifier that came from git or the engine (a symbol, a
path, a line number, a worktree folder, a branch, an agent name, an HTTP route) and is cleaned
first: only letters and digits, of any script (with the marks some scripts write their letters
with), and ``_ . : / - [ ]`` survive, never a space, a control or direction character, a symbol
or ``<`` or ``>`` but in a nested function's ``<locals>``, and each value is cut to a short length. A route's path
is shown only when it is made of a path's characters and parameters (``/users/{uid}``,
``/users/<int:uid>``), else left out; where the route is declared still says which it is.
Nothing another session wrote (a prompt, a message, a comment, a default value's text, a test's
own message) ever reaches a note, so one session cannot steer another through it: the together
check's note names only the error and where it happened, never the line of output it failed
with. Each note says what its analysis covers and is cut to ``MAX_NOTE`` characters.

A teammate's branch is named by their cleaned handles and the branch ("teammate asha (branch
feat/refunds)"), and only reasons of the forms this version knows are put in words. Leave out
long or malformed labels, markup, and instruction overrides, even when written as identifiers. Nothing
else of their record (a task line, an email, a device, a session id) reaches a note, and each
note says that nobody on that branch is told from here: their own machine tells their sessions.
"""
import os
import re
import time
import unicodedata

from orchestraty import sessionkinds, usercommand
# Claude Code's hook outputs, under the names they had here. Each agent's own are in its adapter.
from orchestraty.adapters.claude import post_tool_output, pre_tool_output, stop_output  # noqa: F401

MAX_NOTE = 1200
MAX_VALUE = 120
MAX_REASON = 80
MAX_ITEMS = 6
COVERAGE = "Static calls inside functions only; calls at module level and dynamic calls are not analysed."
TS_COVERAGE = ("TypeScript, heuristic: calls not resolved; a use is a file that imports it and names it, which "
               "is all the evidence there is.")


def _coverage(finding):
    """What a note's analysis covers: static calls, or for TypeScript, import evidence."""
    return TS_COVERAGE if finding.get("detail", {}).get("heuristic") else COVERAGE
_SAFE = "_.:/-[]"
_SAFE_REASON = "_ *./"                                # reasons are our own words around identifiers
_WRITTEN = ("Nd", "Mn", "Mc")                         # digits, and the marks letters are written with
_TEAM_LABEL = re.compile(r"[A-Za-z0-9_.:/+\-]+")
_TEAM_EMPHASIS = re.compile(r"(?<![A-Za-z0-9_])_+[A-Za-z0-9][A-Za-z0-9_.:/+\-]*_+(?![A-Za-z0-9_])")
_OVERRIDE = re.compile(r"(?:ignore|disregard|forget|override|bypass)"
                       r"(?:the|your|all|any|previous|prior|earlier|above|existing|original|current|"
                       r"system|developer|user|safety|security){0,5}"
                       r"(?:instruction|prompt|rule|message|directive|constraint|guideline)")
LOCALS = "<locals>"         # a nested function's qualname part (a route's handler): the only < and > a name keeps
# A route's path as a note may show it: a path's characters, and parameters {uid}, {p:path}, <uid>, <int:uid>.
_ROUTE_PATH = re.compile(r"(?:[A-Za-z0-9_.:/-]|\{[A-Za-z_]\w*(?::\w+)?\}|<(?:\w+:)?[A-Za-z_]\w*>)*", re.ASCII)
UNSHOWN_PATH = "(a path with characters a note leaves out)"
_PARAMETER = re.compile(r"<(?:(\w+):)?([A-Za-z_]\w*)>", re.ASCII)   # Flask's and Django's <int:uid>
# Where a runner says a test failed, at the start of its line: "FAILED tests/a.py::test_x", or
# "a.py:5:" (mypy, pytest's location line). The error is the name that starts what follows:
# "TypeError: ...", pytest's "E   TypeError: ...", the summary's "- TypeError: ...".
_FAILED_TEST = re.compile(r"(?:FAIL(?:ED)?|ERROR):?\s+([A-Za-z0-9_./-]+\.[A-Za-z0-9]+(?:::[A-Za-z0-9_.-]+(?:\[[^\]]*\])?)+)")
_AT_LINE = re.compile(r"([A-Za-z0-9_./-]+\.[A-Za-z0-9]+):([0-9]+):")
_ERROR_NAME = re.compile(r"(?:E\s+)?(?:[A-Za-z_][\w.]*\.)?([A-Z][A-Za-z0-9_]*(?:Error|Exception))(?=:|\s*$)", re.ASCII)
AGENTS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "git": "plain-git"}
CLOUD = sessionkinds.CLOUD  # a cloud agent's branch: its agent works elsewhere and is never told
TEAM = sessionkinds.TEAM    # a teammate's branch: their machine tells their own agents


def _kept(c, safe):
    """Whether a character stands in a note as it is: a letter or digit of any script, a mark a
    script writes its letters with (as Devanagari does), or one of the ASCII characters `safe`.
    Never a control, format (direction) or space character, a symbol or other punctuation."""
    if c.isascii():
        return c.isalnum() or c in safe
    category = unicodedata.category(c)
    return category[0] == "L" or category in _WRITTEN


def _sub(text, safe):
    return "".join(c if _kept(c, safe) else "?" for c in text)


def clean(value, limit=MAX_VALUE):
    """An identifier made safe to place in a note: no space, no < or > but a qualname's <locals>."""
    text = LOCALS.join(_sub(part, _SAFE) for part in str(value).split(LOCALS))
    return text if len(text) <= limit else text[:limit - 1] + "~"


def printable(value, limit=None):
    """Text as it was written, but for its control and format characters (a line break, an
    escape, a direction mark), each made "?": one line, which a terminal shows as text."""
    text = "".join(c if c.isprintable() else "?" for c in str(value))
    return text if limit is None or len(text) <= limit else text[:limit - 1] + "~"


def _unsafe_team_text(value):
    """Reject emphasis delimiters and override phrases disguised as identifiers."""
    text = str(value)
    return bool(_TEAM_EMPHASIS.search(text) or _OVERRIDE.search(re.sub(r"[^a-z]", "", text.lower())))


def _field(value, team, fallback="a path", limit=MAX_VALUE, nested=False):
    if team:
        text = str(value)
        label = text.replace(f".{LOCALS}.", ".") if nested else text
        if len(text) > limit or not _TEAM_LABEL.fullmatch(label) or _unsafe_team_text(label):
            return fallback
    return clean(value, limit)


def _name(symbol, team=False):
    """'path::Qual.name' -> 'Qual.name'."""
    return _field(symbol.split("::", 1)[-1], team, "the function", nested=True)


def _path(symbol_or_file, team=False):
    return _field(symbol_or_file.split("::", 1)[0], team)


def _lines(lines):
    lines = [int(n) for n in lines if isinstance(n, int) and not isinstance(n, bool)][:MAX_ITEMS]
    if not lines:
        return ""
    return (" (line " if len(lines) == 1 else " (lines ") + ", ".join(str(n) for n in lines) + ")"


def _list(items, render):
    shown = [render(i) for i in items[:MAX_ITEMS]]
    more = len(items) - len(shown)
    return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def clean_route(method, path, team=False):
    """A route, its method and path, made safe to place in a note: the path as it is when it is
    made only of a path's characters and parameters, else left out (a regular expression, a
    space, a quote, anything else); where the route is declared still says which it is."""
    path = str(path)
    if not _ROUTE_PATH.fullmatch(path) or (team and (len(path) > MAX_VALUE or _unsafe_team_text(path))):
        path = UNSHOWN_PATH
    else:                                           # a parameter in braces: nothing in a note looks like a tag
        path = _PARAMETER.sub(lambda m: "{" + (m.group(1) + ":" if m.group(1) else "") + m.group(2) + "}", path)
    if len(path) > MAX_VALUE:
        path = path[:MAX_VALUE - 1] + "~"
    kind = "HTTP" if team and _unsafe_team_text(method) else re.sub(r"[^A-Z?]", "?", str(method).upper())[:12]
    return f"{kind} {path}"


def clean_reason(value):
    """One reason a contract changed (our own words around identifiers) made safe to place in a note.
    In one too long, the names are shortened, each with "~" at its end, so our own words stay whole."""
    text = _sub(str(value), _SAFE_REASON)
    for width in range(64, 15, -4):
        if len(text) <= MAX_REASON:
            return text
        text = " ".join(w if len(w) <= width else w[:width - 1] + "~" for w in text.split(" "))
    return text if len(text) <= MAX_REASON else text[:MAX_REASON - 1].rsplit(" ", 1)[0] + "~"


def _reasons(reasons):
    kept = [clean_reason(r) for r in reasons[:3]]
    return "; ".join(kept) or "its contract changed"


def _names(people):
    """'asha', 'asha and bob', or 'asha, bob and 1 more'."""
    if len(people) <= 2:
        return " and ".join(people)
    return f"{people[0]}, {people[1]} and {len(people) - 2} more"


def _team(session):
    """Who to agree with, the branch label and number of names shown. The cleaned handles, or
    None for the user's own work on another machine (``own``, with no one else on it). A row
    that names nobody is "that teammate", never taken for the user's own work."""
    from orchestraty.team import grammar
    handles = session.get("people") or []
    people = [p for p in handles if grammar.person(p) and not _unsafe_team_text(p)]
    who = _names(people) if people else (None if not handles and session.get("own") else "that teammate")
    branch = str(session.get("branch") or "").split("/", 1)[-1]
    label = _field(branch, True, "name withheld", limit=60) if grammar.branch(branch) else "name withheld"
    return who, f"branch {label}", len(people)


def _team_reasons(reasons):
    """A teammate's reasons, only those of the forms this version knows (the rest is no reason
    it can put in words: "its contract changed")."""
    from orchestraty.team import grammar
    kept = []
    for reason in map(str, reasons):
        if grammar.reason(reason) and not _unsafe_team_text(reason):
            path = grammar.reason_path(reason)
            if path is None or _field(path, True, ""):
                kept.append(reason)
    return kept


def describe(session):
    """'another Claude Code session (worktree wt-b, branch feat-b)' from a session row; for a
    teammate's branch, 'teammate asha (branch feat/refunds)', by their cleaned handles only."""
    agent = session.get("agent", "")
    if agent == TEAM:
        who, where, count = _team(session)
        if who is None:
            return f"your user's work on another machine ({where})"
        if not count:
            return f"a teammate ({where})"
        return f"teammate{'s' if count > 1 else ''} {who} ({where})"
    if agent == CLOUD:
        return f"the cloud branch {clean(session.get('branch') or '?', 80)}"
    where = f"worktree {clean(os.path.basename(session.get('worktree', '')) or '?', 60)}"
    if session.get("branch"):
        where += f", branch {clean(session['branch'], 60)}"
    if agent == sessionkinds.LEVEL0:
        return f"changes made outside any agent session ({where})"
    return f"another {AGENTS.get(agent, clean(agent, 30))} session ({where})"


def _cap(text):
    """The note, cut to MAX_NOTE characters at a word, keeping the coverage sentence it ends with:
    what the analysis covers must reach the agent whatever the length of the list before it."""
    text = "Orchestraty: " + text
    if len(text) <= MAX_NOTE:
        return text
    tail = next((" " + c for c in (COVERAGE, TS_COVERAGE) if text.endswith(" " + c)), "")
    room = MAX_NOTE - len(tail) - 1
    head = text[:len(text) - len(tail)][:room]
    cut = head.rfind(" ")
    if cut > room // 2:
        head = head[:cut]
    return head.rstrip(" ;,:") + "~" + tail


def both_forms(reasons):
    """A way to write a use that works before and after the change, from its first reason that
    has one, or None (a new required argument, for one, has none)."""
    for r in reasons:
        if r == "positional parameters reordered" or "can no longer be passed by position" in r:
            return "passing the arguments by name works with both forms"
        if (r.startswith("parameter ") and " renamed to " in r) or "can no longer be passed by name" in r:
            return "passing it by position works with both forms"
        if r == "*args removed":
            return "passing no extra positional arguments works with both forms"
        if r == "**kwargs removed":
            return "passing only the named parameters works with both forms"
        if r.startswith("parameter ") and r.endswith(" removed"):
            return "leaving that argument out works with both forms, where it was optional"
    return None


def for_user(finding, changer, before_edit=True, elsewhere=True):
    """O3/O4, to the session whose file uses what another session broke or removed; given
    before its next edit of that file, or with its next tool result (before_edit=False).
    `elsewhere`: the change is in another working tree, so this session's copy lacks it."""
    d = finding["detail"]
    team = changer.get("agent") == TEAM
    uses = _list(d.get("uses", []), lambda u: _name(u["symbol"], team) + _lines(u.get("lines", [])))
    target = f"{_name(finding['symbol'], team)} in {_path(finding['symbol'], team)}"
    reasons = _team_reasons(d.get("reasons", [])) if team else d.get("reasons", [])
    hint = None
    if finding["rule"] == "O4":
        what = f"{describe(changer)} removed {target}."
    else:
        what = f"{describe(changer)} changed the contract of {target}: {_reasons(reasons)}."
        if d.get("moved_to"):
            what += f" It now lives in {_path(d['moved_to'], team)}."
        hint = both_forms([str(r) for r in reasons])
    cloud = changer.get("agent") == CLOUD
    if elsewhere and team:
        what += (" Their Orchestraty reports it from commits that are not on the remote yet, so it is not checked "
                 "here; both meet when merged." if d.get("evidence") == "record" else
                 " The change is committed on that branch and not merged yet, so your copy does not show it; both "
                 "meet when merged.")
    elif elsewhere:
        what += (f" The change is in that {'branch' if cloud else 'worktree'}, so your copy does not show it yet; "
                 "both meet when merged.")
    when = "before you change this file" if before_edit else "in the code you changed"
    if team:
        who = _team(changer)[0]
        act = f": {hint}; otherwise tell your user" if hint else ", and tell your user"
        tail = (f" if the old form must stay, so they can agree with {who}: nobody on that branch is told from here."
                if who else " if the old form must stay, so you can line the two up with your user.")
    elif cloud:
        act = f": {hint}; otherwise tell your user" if hint else ", and tell your user"
        tail = " if the old form must stay: the agent on that branch works elsewhere and is not told."
    else:
        act = f": {hint}; otherwise agree" if hint else ", and agree"
        tail = " with that session if the old form must stay."
    return _cap(f"{what} {_field(finding['file'], team)} uses it: {uses}. Check these uses {when}{act}{tail} "
                f"{_coverage(finding)}")


def for_changer(finding, user, told=None):
    """O3/O4, to the session that broke or removed something another session's file uses.
    `told`: whether that session gets a note of its own before it next edits the file ("next":
    with its next step, for an agent that takes no note before an edit); by default, unless it
    is a plain-git session (no session with Orchestraty works there)."""
    d = finding["detail"]
    team = user.get("agent") == TEAM
    uses = _list(d.get("uses", []), lambda u: _name(u["symbol"], team) + _lines(u.get("lines", [])))
    reasons = _team_reasons(d.get("reasons", [])) if team else d.get("reasons", [])
    how = "removed" if finding["rule"] == "O4" else f"changed ({_reasons(reasons)})"
    if told is None:
        told = user.get("agent") not in sessionkinds.NO_NOTES
    if team:
        then = ("Orchestraty on their machine tells their sessions once your change is pushed; if the old form must "
                "stay, mention it to your user.")
    elif user.get("agent") == CLOUD:
        then = "The agent on that branch works elsewhere and is not told; mention it to your user."
    elif told == "next":
        then = "That session is told with its next step."
    elif told:
        then = "That session is told before it next edits that file."
    else:
        then = "No session with Orchestraty works in that worktree, so nobody there is told; mention it to your user."
    return _cap(f"{_name(finding['symbol'], team)} in {_path(finding['symbol'], team)}, which you {how}, is used in "
                f"{_field(finding['file'], team)} by {describe(user)}: {uses}. {then} {_coverage(finding)}")


def for_both(finding, other):
    """O2, to each of two sessions changing the same function."""
    team = other.get("agent") == TEAM
    what = f"{describe(other)} is also changing {_name(finding['symbol'], team)} in {_path(finding['symbol'], team)}"
    if team:
        agree = _team(other)[0]
        who = f", who can agree with {agree}," if agree else ""
        return _cap(f"{what}, committed on that branch. Nobody on that branch is told from here: settle on one "
                    f"version with your user{who} before either is merged.")
    settle = ("The agent on that branch works elsewhere and is not told: settle on one version with your user "
              "before either is merged." if other.get("agent") == CLOUD else
              "Agree on one version before either of you merges.")
    return _cap(f"{what}. " + settle)


def _route_done(change, who, team=False):
    """What `who` ("you", or "that session") did to a route, from O5's detail for one session."""
    if change.get("kind") == "removed":
        return f"{who} removed it"
    if change.get("kind") == "added":
        return f"{who} added it"
    if change.get("to"):
        method, _, path = str(change["to"]).partition(" ")
        return f"{who} changed it to {clean_route(method, path, team)}"
    method, _, path = str(change.get("from", "")).partition(" ")
    return f"{who} changed {clean_route(method, path, team)} into it"


def same_route(finding, me, other):
    """O5, to each of two sessions that changed the same HTTP route (its method and path),
    about the other one."""
    d = finding["detail"]
    changes = d.get("changes") or {}
    mine, theirs = changes.get(me) or {}, changes.get(other["id"]) or {}
    team = other.get("agent") == TEAM
    file, line = mine.get("file") or finding.get("file") or "", mine.get("line")
    at = f" at line {int(line)}" if isinstance(line, int) else ""
    where = f", declared in {_path(file, team)}{at}" if file else ""
    route = clean_route(d.get("method", ""), d.get("path", ""), team)
    if team:
        agree = _team(other)[0]
        agree = f", who can agree with {agree}," if agree else ""
        who = "that branch"
        settle = f"Nobody on that branch is told from here: settle the route with your user{agree} before either is merged."
    elif other.get("agent") == CLOUD:
        who, settle = "that branch", ("The agent on that branch works elsewhere and is not told: settle the route "
                                      "with your user before either is merged.")
    elif other.get("agent") == sessionkinds.LEVEL0:
        who, settle = "they", "No session with Orchestraty works there, so nobody there is told; mention it to your user."
    else:
        who, settle = "that session", "Agree with that session on the route's method and path before either of you merges."
    return _cap(f"{_who(other)} is also changing the HTTP route {route}{where} (rule O5): "
                f"{_route_done(theirs, who, team)}, and {_route_done(mine, 'you', team)}. {settle}")


def same_folder(other):
    """W1, to each of two sessions with hooks working in one worktree, about the other one.
    It only informs: in steer mode too, nothing is held back."""
    agent = other.get("agent", "")
    where = f"branch {clean(other['branch'], 60)}" if other.get("branch") else "detached HEAD"
    return _cap(f"another {AGENTS.get(agent, clean(agent, 30))} session ({where}) is working in this same folder. "
                "Its edits, branch switches and commits change this folder for you too, so either session can "
                "overwrite or switch the other's uncommitted work. To keep your work apart, use a separate worktree "
                "(`git worktree add <folder> -b <branch>`), or ask your user.")


def left_behind(finding):
    """O6, to the session that broke a contract, at the end of its turn."""
    d = finding["detail"]
    left = _list(d.get("left", []), lambda c: f"{_name(c['symbol'])} in {_path(c['file'])}" + _lines(c.get("lines", [])))
    return _cap(f"you changed the contract of {_name(finding['symbol'])} in {_path(finding['symbol'])} "
                f"({_reasons(d.get('reasons', []))}). These callers still use it and no session has updated "
                f"them: {left}. Update them, or say why they need no change. {COVERAGE}")


def reserved(claim, team=False):
    """What a claim reserves, cleaned: a file, "the folder pkg/", or "charge in a.py"."""
    if claim["kind"] == "symbol":
        return f"{_name(claim['target'], team)} in {_path(claim['file'], team)}"
    if claim["kind"] == "area":
        label = _field(claim["target"], team, "")
        return f"the folder {label}/" if label or not team else "a folder"
    return _field(claim["target"], team)


def _who(session):
    """Another session, as a note names it; a plain-git one is someone outside any agent session."""
    if session.get("agent") == sessionkinds.LEVEL0:
        return "someone working outside any agent session (" + describe(session).split(" (", 1)[-1]
    return describe(session)


def claimed(claim, claimer, before_edit=True, ask=None):
    """A claim, to another session: before it edits what the claim covers (for a function or
    class, the file that defines it; for a folder, any file in it), or with its next step when
    it has changed that already (before_edit=False). `ask`, for a hard claim: True when this
    edit waits for the user's answer, False when the agent cannot be made to wait."""
    who = _who(claimer)
    until = time.strftime("%Y-%m-%d %H:%M", time.localtime(claim["expires"] / 1e9))   # a claim can last into tomorrow
    number = int(claim["id"])
    how = "hard claim" if claim["hard"] else "claim"
    what = f"{who} has claimed {reserved(claim)} until {until} ({how} #{number})."
    if not before_edit:
        then = "You have changed it in your worktree: agree with that session, or ask your user, before you go on."
    elif ask:
        then = "This edit waits for the user's answer: leave it to that session unless the user agrees."
    elif ask is False:
        then = ("This session cannot be made to wait for its user before an edit, so this note only informs: ask your "
                "user before you change it.")
    else:
        then = "Leave it to that session, or agree with it before you change it."
    return _cap(f"{what} {then} The user can end the claim with orch release {number}.")


def _planned_item(item, team=False):
    """A declared or claimed item as a note names it: "charge in a.py", "the folder pkg/" or a path.
    `team`: a teammate's record named it, so a name that could be anything else is left out."""
    if item.get("symbol"):
        return f"{_name(item['symbol'], team)} in {_path(item['symbol'], team)}"
    if item.get("kind") == "area":
        label = _field(item.get("path", ""), team, "")
        return f"the folder {label}/" if label or not team else "a folder"
    return _field(item.get("path", ""), team)


def planned_overlap(finding, me, other):
    """O7, to each of two sessions whose declared or claimed work overlaps, about the other one:
    what each named, where one named more than the overlap (a claimed folder that holds a
    declared file). It only informs: in steer mode too, nothing is held back."""
    d = finding["detail"]
    how = d.get("how") or {}
    named = d.get("named") if isinstance(d.get("named"), dict) else {}
    team = other.get("agent") == TEAM
    what = (f"{_name(finding['symbol'], team)} in {_path(finding['symbol'], team)}" if finding.get("symbol")
            else _field(finding["file"], team))
    mine = "claimed" if how.get(me) == "claimed" else "declared"
    theirs = "claimed" if how.get(other["id"]) == "claimed" else "declared"
    until = ""
    if team:
        ends = (d.get("until") or {}).get(other["id"])
        until = " on their machine"
        if isinstance(ends, int):
            until += f", until {time.strftime('%Y-%m-%d %H:%M', time.localtime(ends / 1e9))}"
    my_item, their_item = named.get(me), named.get(other["id"])
    if my_item and their_item:
        said = (f"has {theirs} {_planned_item(their_item, team)}{until}, and you have {mine} {_planned_item(my_item)}: "
                f"both hold {what}")
    elif their_item:
        said = f"has {theirs} {_planned_item(their_item, team)}{until}, which holds {what} that you have {mine}"
    elif my_item:
        said = f"has {theirs} {what}{until}, which is in {_planned_item(my_item)} that you have {mine}"
    else:
        said = f"has {theirs} {what}{until}, which you have {mine} too"
    if team:
        return _cap(f"{_who(other)} {said} (rule O7). Across machines a claim only informs: agree with your user before "
                    "either of you goes on; nothing is held back.")
    return _cap(f"{_who(other)} {said} (rule O7). Agree with that session on who changes it before either of you "
                "goes on; nothing is held back.")


def team_claimed(claim, teammate, before_edit=True, shared_at=None):
    """A teammate's claim (team_planned), to a session here before it edits what the claim covers,
    or with its next step when it has changed that already (before_edit=False). Across machines
    a claim only informs, whatever its kind: no number, nothing to release, never an ask.
    `shared_at`: when their record that holds it was sealed (seconds)."""
    until = time.strftime("%Y-%m-%d %H:%M", time.localtime(claim["until"] / 1e9))      # it can last into tomorrow
    shared = (f" (shared through git at {time.strftime('%Y-%m-%d %H:%M', time.localtime(shared_at))})"
              if isinstance(shared_at, (int, float)) and shared_at else "")
    head = f"{describe(teammate)} has claimed {reserved(claim, team=True)} until {until}, on their machine{shared}."
    if before_edit:
        then = ("Across machines a claim only informs, whatever its kind: leave it to them, or ask your user before you "
                "change it.")
    else:
        then = ("Across machines a claim only informs, whatever its kind. You have changed it in your worktree: ask "
                "your user before you go on.")
    return _cap(f"{head} {then}")


def failure(line):
    """The error a failing line of output names and where it happened, each cleaned or "":
    ("TypeError", "tests/test_a.py::test_x"). The rest of the line is the merged code's own
    output, another session's words among it, so nothing an agent reads quotes it."""
    line, where = str(line or "").strip(), ""
    test = _FAILED_TEST.match(line) or _AT_LINE.match(line)
    if test:
        where = test.group(1) if test.re is _FAILED_TEST else f"{test.group(1)}:{test.group(2)}"
        line = line[test.end():].lstrip(" -:")
    error = _ERROR_NAME.match(line)
    return (clean(error.group(1), 60) if error else ""), (clean(where) if where else "")


def failed_with(line):
    """What a failing line of output names, for a note: " with TypeError at tests/test_a.py::test_x",
    or less, or ""."""
    error, where = failure(line)
    return (f" with {error}" if error else "") + (f" at {where}" if where else "")


def together_fails(result, other):
    """The together check, to each of two sessions whose working copies pass the user's check
    alone and fail it together. The command is the user's own; of the line the check failed
    with, only the error's name and where it happened (see failed_with)."""
    command = usercommand.clean_line(result["command"], 120)
    said = failed_with(result.get("first_failing_line"))
    return _cap(f"each passes alone, your working copy and that of {_who(other)}; together `{command}` fails{said}. "
                "Orchestraty's together check merged the two working copies in a folder of its own and ran it there; "
                "agree with that session on which change gives way.")


def _one_folder(a, b):
    return bool(a) and bool(b) and os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def about(finding, me, sessions):
    """What a finding tells one session it involves (`me`, a session row), in the notes' words:
    for the MCP tool my_overlaps and for a handoff. `sessions`: {session id: session row}."""
    others = [sessions[x] for x in finding["sessions"] if x != me["id"] and x in sessions]
    other = others[0] if others else None
    rule = finding["rule"]
    if rule in ("O3", "O4") and finding["receiver"] == me["id"] and finding["changer"] in sessions:
        changer = sessions[finding["changer"]]
        return for_user(finding, changer, before_edit=bool(finding["detail"].get("latent")),
                        elsewhere=not _one_folder(changer["worktree"], me["worktree"]))
    if rule in ("O3", "O4") and finding["changer"] == me["id"] and finding["receiver"] in sessions:
        return for_changer(finding, sessions[finding["receiver"]])
    if rule == "O6":
        return left_behind(finding)
    if rule == "O2" and other:
        return for_both(finding, other)
    if rule == "O5" and other:
        return same_route(finding, me["id"], other)
    if rule == "W1" and other:
        return same_folder(other)
    if rule == "O7" and other:
        return planned_overlap(finding, me["id"], other)
    if rule == "S1" and finding["receiver"] == me["id"] and finding["changer"] in sessions:
        return parent_moved(finding, sessions[finding["changer"]])
    if rule == "S1" and other:
        return _cap(f"{describe(other)} builds on this session's branch, and commits of yours that its copy does not "
                    f"have changed {_name(finding['symbol'])} in {_path(finding['symbol'])}, which its changes use or "
                    "change too: it is told to update from your branch.")
    if rule == "S2" and other:
        return builds_on(finding, me["id"], other)
    team = other is not None and other.get("agent") == TEAM
    if rule == "O1" and other:
        return _cap(f"{describe(other)} has also changed {_field(finding['file'], team, limit=200)}.")
    return _cap(f"{rule} {_field(finding['symbol'] or finding['file'], team, limit=200)}.")


def parent_moved(finding, parent):
    """S1, to a session whose base is on another open branch (`parent`, the session or branch that
    branch is): it moved on, in commits this session's copy does not have, and changed the contract
    of a function this session's changes use, or one it changes too."""
    d = finding["detail"]
    team = parent.get("agent") == TEAM
    target = f"{_name(finding['symbol'], team)} in {_path(finding['symbol'], team)}"
    reasons = _team_reasons(d.get("reasons", [])) if team else [r for r in d.get("reasons", [])
                                                                 if not str(r).startswith("moved from ")]
    if d.get("kind") == "removed":
        what = f"removed {target}"
    elif d.get("kind") == "moved" and d.get("moved_to"):
        what = f"moved {target} to {_path(d['moved_to'], team)}" + (f" ({_reasons(reasons)})" if reasons else "")
    else:
        what = f"changed the contract of {target}: {_reasons(reasons)}"
    commits = [str(c) for c in d.get("commits", []) if isinstance(c, str)]
    count = f"{len(commits)} commit{'s' if len(commits) != 1 else ''}" if commits else "commits"
    listed = f" ({_list(commits, lambda c: clean(c[:12], 12))})" if commits else ""
    uses = _list(d.get("uses", []), lambda u: f"{_name(u['symbol'], team)} in {_path(u['symbol'], team)}"
                 + _lines(u.get("lines", [])))
    said = []
    if d.get("uses"):
        said.append(f"Your changes use it: {uses}.")
    if d.get("changes_it"):
        said.append("Your changes change it too.")
    check = "these uses" if d.get("uses") else "your change of it"
    tail = " Nobody on that branch is told from here: their own machine tells their sessions." if team else ""
    return _cap(f"This session builds on the work of {describe(parent)}, and that branch has moved on: in {count} "
                f"your copy does not have{listed}, it {what}. {' '.join(said)} Update from that branch before you go "
                f"on (merge it into yours, or rebase onto it), then check {check} against the new form.{tail} "
                f"{_coverage(finding)}")


def builds_on(finding, me, other):
    """S2, for the MCP tool my_overlaps and a handoff: one session's branch builds on the other's."""
    d = finding["detail"]
    if d.get("parent") == me:
        return _cap(f"{describe(other)} builds on this session's branch: merge this one first, and it updates "
                    "from yours.")
    return _cap(f"This session builds on the branch of {describe(other)}: it is told when that branch changes the "
                "contract of a function its changes use.")


def more_waiting(count):
    """The last line of a slot that holds only some of the notes waiting for it."""
    return _cap(f"{count} more note{'s' if count != 1 else ''} wait for a later step, and come with it.")


def push_line(findings, team_uses=()):
    """The one line shown at push for the O6 findings still open in a worktree, and the uses of
    its changes on teammates' branches (`team_uses`: [(O3 or O4 finding, the teammate's session)]),
    or ""."""
    if not findings and not team_uses:
        return ""
    line = "orchestraty: "
    if findings:
        first = findings[0]
        left = first["detail"].get("left", [])
        more = f" and {len(findings) - 1} more change(s)" if len(findings) > 1 else ""
        line += (f"{len(left)} caller(s) of {_name(first['symbol'])} still use its old form "
                 f"({_list(left, lambda c: _name(c['symbol']))}){more}")
    if team_uses:
        changed = list(dict.fromkeys(f["symbol"] for f, _ in team_uses))
        what = _name(changed[0]) + (f" and {len(changed) - 1} more" if len(changed) > 1 else "")
        verb = "is" if len(changed) == 1 else "are"
        where = _used_on(list({t["id"]: t for _, t in team_uses}.values()))
        if findings and changed == [findings[0]["symbol"]]:
            line += f"; it is also used on {where}"
        elif findings:
            line += f"; {what}, which this branch changed, {verb} also used on {where}"
        else:
            line += f"{what}, which this branch changed, {verb} used on {where}"
    return (line + ". Run: orch status")[:400]


def _used_on(teammates):
    """"1 teammate's branch (asha: feat/refunds)", or the user's own branch on another machine."""
    def one(t):
        who, where, _ = _team(t)
        return f"{who}: {where[len('branch '):]}" if who else f"you, on another machine: {where[len('branch '):]}"
    if len(teammates) == 1 and _team(teammates[0])[0] is None:
        return f"your {_team(teammates[0])[1]} on another machine"
    noun = "teammate's branch" if len(teammates) == 1 else "teammates' branches"
    return f"{len(teammates)} {noun} ({_list(teammates, one)})"
